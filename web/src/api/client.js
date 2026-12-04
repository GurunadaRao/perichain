const BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/+$/, '')

export class ApiError extends Error {
  constructor({ status, code = '', correlationId = null, details = [], statusText = '' }) {
    super(code || statusText || 'Request failed')
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.correlationId = correlationId
    this.details = details
  }
}

export async function request(path, { method = 'GET', body, token, signal } = {}) {
  const headers = {}
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (token) headers.Authorization = `Bearer ${token}`

  let response
  try {
    response = await fetch(`${BASE_URL}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    })
  } catch {
    throw new ApiError({ status: 0, code: 'NETWORK_ERROR' })
  }

  const contentType = response.headers.get('content-type') ?? ''
  let payload = null
  if (contentType.includes('application/json')) {
    try {
      payload = await response.json()
    } catch {
      payload = null
    }
  }

  if (!response.ok) {
    const envelope = payload && typeof payload.error === 'object' && payload.error ? payload.error : {}
    throw new ApiError({
      status: response.status,
      code: typeof envelope.code === 'string' ? envelope.code : '',
      correlationId: typeof envelope.correlation_id === 'string' ? envelope.correlation_id : null,
      details: Array.isArray(envelope.details) ? envelope.details : [],
      statusText: response.statusText,
    })
  }

  return payload
}
