import { useState, type FormEvent } from "react"
import { PageHeader } from "@/components/PageLayout"
import { panelClass } from "@/components/ProjectControls"
import { Button } from "@/components/ui/button"
import { Textarea } from "@/components/ui/textarea"

const MAX_PROMPT_LENGTH = 4_000

export default function App() {
  const [prompt, setPrompt] = useState("")
  const [reply, setReply] = useState("")
  const [error, setError] = useState("")
  const [isSubmitting, setIsSubmitting] = useState(false)
  const canSubmit = Boolean(prompt.trim()) && !isSubmitting

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSubmit) return

    setIsSubmitting(true)
    setError("")
    setReply("")

    try {
      const response = await fetch("/api/agent", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt: prompt.trim() }),
      })
      const data = await response.json()

      if (!response.ok) {
        setError(typeof data.detail === "string" ? data.detail : "The agent request failed.")
        return
      }

      setReply(data.reply)
    } catch {
      setError("Could not reach the API. Check that the backend is running.")
    } finally {
      setIsSubmitting(false)
    }
  }

  return (
    <div className="max-w-2xl">
      <PageHeader title="Agent playground" />

      <form
        onSubmit={handleSubmit}
        className={panelClass}
      >
        <div className="space-y-2">
          <label htmlFor="prompt" className="block text-sm font-medium">
            Prompt
          </label>
          <Textarea
            id="prompt"
            value={prompt}
            onChange={(event) => setPrompt(event.target.value)}
            placeholder="What time is it in UTC?"
            rows={4}
            maxLength={MAX_PROMPT_LENGTH}
            disabled={isSubmitting}
            required
            className="min-h-28 resize-y"
          />
        </div>

        <Button type="submit" disabled={!canSubmit}>
          {isSubmitting ? "Running agent…" : "Run agent"}
        </Button>

        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
      </form>

      <div aria-live="polite">
        {reply && (
          <section
            aria-labelledby="response-heading"
            className={panelClass + " mt-4"}
          >
            <h2 id="response-heading" className="text-sm font-medium">
              Response
            </h2>
            <p className="mt-2 whitespace-pre-wrap wrap-anywhere text-sm leading-relaxed">
              {reply}
            </p>
          </section>
        )}
      </div>
    </div>
  )
}
