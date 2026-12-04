import { AUTH_ME_PATH, logout, refresh } from '../api/auth.js'
import { request } from '../api/client.js'

let session = null
let refreshPromise = null
let signOutPromise = null

export function getSession() {
  return session
}

export function setTokens(tokens) {
  session = {
    accessToken: tokens.access_token,
    refreshToken: tokens.refresh_token,
    tokenType: tokens.token_type,
    expiresIn: tokens.expires_in,
    profile: session?.profile ?? null,
  }
}

export function setProfile(profile) {
  if (session) session = { ...session, profile }
}

export function clearSession() {
  session = null
  refreshPromise = null
}

export function refreshSession() {
  if (refreshPromise) return refreshPromise
  const consumedToken = session?.refreshToken
  if (!consumedToken) return Promise.resolve(false)

  refreshPromise = (async () => {
    try {
      const tokens = await refresh(consumedToken)
      // The backend consumes refresh tokens atomically. Always store the newly
      // returned token and never reuse the one that was just consumed.
      setTokens(tokens)
      return true
    } catch (error) {
      if (error.status === 401) clearSession()
      return false
    } finally {
      refreshPromise = null
    }
  })()

  return refreshPromise
}

export async function authenticatedRequest(path, options = {}) {
  try {
    return await request(path, { ...options, token: session?.accessToken })
  } catch (error) {
    if (error.status !== 401) throw error
    const refreshed = await refreshSession()
    if (!refreshed) throw error
    return request(path, { ...options, token: session?.accessToken })
  }
}

export async function fetchProfile() {
  const profile = await authenticatedRequest(AUTH_ME_PATH)
  setProfile(profile)
  return profile
}

export function signOut() {
  if (signOutPromise) return signOutPromise
  const current = session
  if (!current?.accessToken) {
    clearSession()
    return Promise.resolve()
  }

  signOutPromise = (async () => {
    try {
      await logout(current.accessToken, current.refreshToken)
    } catch {
      // Local state is cleared below regardless of the server response.
    } finally {
      clearSession()
      signOutPromise = null
    }
  })()

  return signOutPromise
}
