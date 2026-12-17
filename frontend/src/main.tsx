import { StrictMode, type ReactNode } from "react"
import { createRoot } from "react-dom/client"
import Playground from "@/App"
import InboxPage from "@/InboxPage"
import ContractPage from "@/ContractPage"
import ProjectsPage, { NewProjectPage } from "@/ProjectsPage"
import ProjectWorkspace from "@/ProjectWorkspace"
import { itemSections, projectItemPath, projectItemSectionPath, projectItemsPath } from "@/projectApi"
import VendorRolodex from "@/VendorRolodex"
import AppShell, { type AppSection } from "@/components/AppShell"
import "./index.css"

type Page = {
  title: string
  content: ReactNode
  section?: AppSection
}

const vendorPage: Page = {
  title: "Vendor rolodex",
  content: <VendorRolodex />,
  section: "vendors",
}

const projectsPage: Page = { title: "Projects", content: <ProjectsPage />, section: "projects" }

const pages: Record<string, Page | undefined> = {
  "/": projectsPage,
  "/vendors": vendorPage,
  "/inbox": { title: "Inbox", content: <InboxPage />, section: "inbox" },
  "/project": projectsPage,
  "/project/new": {
    title: "Create a new project",
    content: <NewProjectPage />,
    section: "projects",
  },
  "/playground": { title: "Agent playground", content: <Playground /> },
}

let pathname = window.location.pathname.replace(/\/$/, "") || "/"
const legacyProjectId = Number(/^\/project\/(\d+)$/.exec(pathname)?.[1])
const query = new URLSearchParams(window.location.search)
const legacyItemId = Number(query.get("item"))
const validLegacyItem = Number.isSafeInteger(legacyItemId) && legacyItemId > 0
const legacyView = query.get("view")
if (Number.isSafeInteger(legacyProjectId) && legacyProjectId > 0 &&
    (legacyView === "items" || (legacyView === "quotes" && validLegacyItem))) {
  pathname = legacyView === "quotes" ? projectItemSectionPath(legacyProjectId, legacyItemId, "quotes")
    : validLegacyItem ? projectItemPath(legacyProjectId, legacyItemId) : projectItemsPath(legacyProjectId)
  query.delete("view")
  query.delete("item")
  window.history.replaceState(window.history.state, "", pathname + (query.size ? "?" + query : "") + window.location.hash)
}
const projectRoute = /^\/project\/(\d+)(\/items(?:\/(\d+)(?:\/(quotes|activity|rfqs(?:\/(?:(\d+)|vendors\/(\d+)))?))?)?)?$/.exec(pathname)
const projectId = Number(projectRoute?.[1])
const itemId = projectRoute?.[3] === undefined ? undefined : Number(projectRoute[3])
const itemSection = projectRoute?.[4]?.split("/")[0]
const itemView = itemSections.find((section) => section.id === itemSection)?.id ?? "spec"
const rfqId = projectRoute?.[5] === undefined ? undefined : Number(projectRoute[5])
const itemVendorId = projectRoute?.[6] === undefined ? undefined : Number(projectRoute[6])
const projectPage: Page | undefined = Number.isSafeInteger(projectId) && projectId > 0 &&
  (itemId === undefined || (Number.isSafeInteger(itemId) && itemId > 0)) &&
  (rfqId === undefined || (Number.isSafeInteger(rfqId) && rfqId > 0)) &&
  (itemVendorId === undefined || (Number.isSafeInteger(itemVendorId) && itemVendorId > 0))
  ? {
      title: "Project workspace",
      content: <ProjectWorkspace projectId={projectId} itemsRoute={Boolean(projectRoute?.[2])}
        itemId={itemId} itemView={itemView} rfqId={rfqId} itemVendorId={itemVendorId} />,
      section: "projects",
    }
  : undefined
const contractRoute = /^\/project\/(\d+)\/contracts\/(\d+)$/.exec(pathname)
const contractPage: Page | undefined = contractRoute ? {
  title: "Supply agreement",
  content: <ContractPage projectId={Number(contractRoute[1])} contractId={Number(contractRoute[2])} />,
  section: "projects",
} : undefined
const page = pages[pathname] ?? contractPage ?? projectPage ?? vendorPage
document.title = page.title

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AppShell section={page.section} pathname={pathname}>
      {page.content}
    </AppShell>
  </StrictMode>,
)
