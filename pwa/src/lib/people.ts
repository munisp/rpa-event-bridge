// Audit fields hold the signed-in person's OIDC subject (a UUID). Show the person's username instead, from the
// directory the bridge fills at each sign-in (GET /api/v1/auth/people). Unknown ids and API-key labels show as-is.
let names: Record<string, string> = {}

export async function loadPeople(client: { get<T>(path: string): Promise<T> }) {
  try {
    names = (await client.get<{ items: Record<string, string> }>('/api/v1/auth/people')).items || {}
  } catch {
    // an older bridge without the directory: keep showing ids
  }
}

export function who(id?: string | null, fallback = ''): string {
  if (!id) return fallback
  return names[id] || id
}
