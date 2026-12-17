import { useEffect, useState } from "react"

export type PersonaId = "procurement" | "legal" | "finance" | "director"
export type ApprovalStage = "legal" | "finance" | "director"
export type Persona = {
  id: PersonaId
  name: string
  role: string
  description: string
  permissions: string[]
  approval_stage: ApprovalStage | null
}
export type PersonaDirectory = {
  items: Persona[]
  current: PersonaId
  default: PersonaId
  director_threshold: { amount: number | string; currency: string }
}

const STORAGE_KEY = "sotant.persona"
export const PERSONA_HEADER = "X-Sotant-Persona"
const personaIds: PersonaId[] = ["procurement", "legal", "finance", "director"]

export function currentPersonaId(): PersonaId {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY)
    return personaIds.includes(stored as PersonaId) ? stored as PersonaId : "procurement"
  } catch {
    return "procurement"
  }
}

export function switchPersona(id: PersonaId) {
  try {
    window.localStorage.setItem(STORAGE_KEY, id)
  } catch {
    // Storage can be unavailable in private windows; the reload then keeps the default persona.
  }
  window.location.reload()
}

/** Adds the active persona to a request so the API can check what it may do. */
export function withPersona(options?: RequestInit): RequestInit {
  const headers = new Headers(options?.headers)
  headers.set(PERSONA_HEADER, currentPersonaId())
  return { ...options, headers }
}

let directory: Promise<PersonaDirectory> | undefined

export function loadPersonas(): Promise<PersonaDirectory> {
  directory ??= fetch("/api/personas", withPersona()).then(async (response) => {
    if (!response.ok) throw new Error("Could not load personas.")
    return await response.json() as PersonaDirectory
  })
  return directory
}

export function usePersonas() {
  const [personas, setPersonas] = useState<PersonaDirectory>()
  useEffect(() => {
    let active = true
    loadPersonas().then((value) => { if (active) setPersonas(value) }, () => undefined)
    return () => { active = false }
  }, [])
  const current = personas?.items.find((entry) => entry.id === currentPersonaId())
  return { personas, current }
}
