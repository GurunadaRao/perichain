import { request } from './client.js'

export const AUTH_ME_PATH = '/api/v1/auth/me'

export function login(email, password) {
  return request('/api/v1/auth/login', { method: 'POST', body: { email, password } })
}

export function refresh(refreshToken) {
  return request('/api/v1/auth/refresh', {
    method: 'POST',
    body: { refresh_token: refreshToken },
  })
}

export function logout(accessToken, refreshToken) {
  return request('/api/v1/auth/logout', {
    method: 'POST',
    token: accessToken,
    body: { refresh_token: refreshToken },
  })
}

export function getMe(accessToken) {
  return request(AUTH_ME_PATH, { token: accessToken })
}
