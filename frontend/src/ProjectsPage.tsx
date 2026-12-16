import { useEffect, useState, type FormEvent } from "react"
import DataTable, { dataColumns } from "@/components/DataTable"
import { PageHeader, projectsLink } from "@/components/PageLayout"
import { ErrorNotice, Field, linkClass, panelClass, useProjectAction } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { requestJson, saveJson, type Project, type ProjectSummary } from "@/projectApi"

const columnHelper = dataColumns<ProjectSummary>()
const columns = columnHelper.columns([
  columnHelper.accessor("name", {
    header: "Project name",
    meta: { rowHeader: true },
    cell: ({ getValue, row }) => <a className={linkClass} href={"/project/" + row.original.id}>{getValue()}</a>,
  }),
  columnHelper.accessor("created_at", {
    header: "Created",
    meta: { cellClassName: "whitespace-nowrap" },
    cell: ({ getValue }) => new Date(getValue()).toLocaleDateString(undefined, { dateStyle: "medium" }),
  }),
])

function CreateProjectAction({ size = "default" }: { size?: "default" | "lg" }) {
  return (
    <Button asChild size={size}>
      <a href="/project/new">Create a new project</a>
    </Button>
  )
}

export default function ProjectsPage() {
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null)
  const [error, setError] = useState("")
  const [attempt, setAttempt] = useState(0)
  const hasProjects = projects !== null && projects.length > 0

  useEffect(() => {
    const controller = new AbortController()
    requestJson<{ items: ProjectSummary[] }>("/api/projects", { signal: controller.signal })
      .then((page) => { if (!controller.signal.aborted) setProjects(page.items) })
      .catch((failure: Error) => { if (!controller.signal.aborted) setError(failure.message) })
    return () => controller.abort()
  }, [attempt])

  return (
    <>
      <PageHeader title="Projects" actions={hasProjects && <CreateProjectAction />} />

      {error && (
        <div className="flex flex-wrap items-center gap-3">
          <ErrorNotice error={error} />
          <Button variant="outline" onClick={() => { setError(""); setAttempt((current) => current + 1) }}>Retry</Button>
        </div>
      )}
      {projects === null && !error && <p role="status" className="text-sm text-muted-foreground">Loading projects…</p>}
      {hasProjects && <DataTable label="Projects" rows={projects} columns={columns} rowId={(project) => String(project.id)} />}
      {projects?.length === 0 && (
        <section
          aria-labelledby="empty-projects-heading"
          className="surface flex min-h-64 flex-col items-center justify-center gap-4 p-6 text-center"
        >
          <h2 id="empty-projects-heading" className="text-lg font-semibold">No projects yet</h2>
          <CreateProjectAction size="lg" />
        </section>
      )}
    </>
  )
}

export function NewProjectPage() {
  const action = useProjectAction()
  const [name, setName] = useState("")
  const [description, setDescription] = useState("")

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void action.run(async () => {
      const project = await saveJson<Project>("/api/projects", { name, description })
      window.location.assign("/project/" + project.id)
    })
  }

  return (
    <>
      <PageHeader title="Create a new project" ancestors={[projectsLink]} />
      <form onSubmit={submit} className={panelClass + " max-w-xl"}>
        <Field label="Project name">
          <Input value={name} onChange={(event) => setName(event.target.value)} required maxLength={200} />
        </Field>
        <Field label="Description">
          <Textarea value={description} onChange={(event) => setDescription(event.target.value)} rows={4} maxLength={4000} />
        </Field>
        <ErrorNotice error={action.error} />
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={action.busy || !name.trim()}>{action.busy ? "Creating…" : "Create project"}</Button>
          <Button asChild variant="outline"><a href="/project">Back to projects</a></Button>
        </div>
      </form>
    </>
  )
}
