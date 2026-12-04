import { useEffect, useRef, useState } from 'react'
import { login } from '../api/auth.js'
import { clearSession, fetchProfile, setTokens } from '../state/session.js'

function messageFor(error) {
  if (error.status === 401) return 'Invalid email or password.'
  if (error.status === 403 && error.code === 'PERMISSION_DENIED') return 'This account cannot sign in here.'
  if (error.status === 429) return 'Too many attempts. Try again later.'
  if (error.status === 422 && error.code === 'VALIDATION_ERROR') return 'Check the highlighted fields.'
  return 'Sign-in failed. Try again.'
}

export default function LoginPage({ onSignedIn }) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [pending, setPending] = useState(false)
  const [formError, setFormError] = useState(null)
  const [fieldErrors, setFieldErrors] = useState({ email: null, password: null })
  const pendingRef = useRef(false)
  const errorRef = useRef(null)

  useEffect(() => {
    if (formError) errorRef.current?.focus()
  }, [formError])

  async function handleSubmit(event) {
    event.preventDefault()
    if (pendingRef.current) return
    pendingRef.current = true
    setPending(true)
    setFormError(null)
    setFieldErrors({ email: null, password: null })

    try {
      const tokens = await login(email, password)
      setTokens(tokens)
      const profile = await fetchProfile()
      onSignedIn(profile)
    } catch (error) {
      clearSession()
      if (error.status === 422 && error.code === 'VALIDATION_ERROR') {
        const issue = error.details.find(
          (detail) => detail && (detail.field === 'email' || detail.field === 'password'),
        )
        if (issue) {
          setFieldErrors((current) => ({
            ...current,
            [issue.field]: issue.issue || 'Check this field.',
          }))
        }
      }
      const showReference = error.status === 0 || error.status >= 500
      setFormError({
        message: messageFor(error),
        correlationId: showReference ? error.correlationId : null,
      })
    } finally {
      pendingRef.current = false
      setPending(false)
    }
  }

  return (
    <main className="page">
      <div className="card">
        <h1 className="title">Sign in</h1>

        {formError && (
          <div className="form-error" role="alert" tabIndex={-1} ref={errorRef}>
            <p className="form-error-message">{formError.message}</p>
            {formError.correlationId && (
              <p className="correlation">Reference {formError.correlationId}</p>
            )}
          </div>
        )}

        <form onSubmit={handleSubmit} noValidate>
          <div className="field">
            <label htmlFor="email">Email</label>
            <input
              id="email"
              name="email"
              type="email"
              autoComplete="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              disabled={pending}
              aria-invalid={Boolean(fieldErrors.email)}
              aria-describedby={fieldErrors.email ? 'email-error' : undefined}
            />
            {fieldErrors.email && (
              <span className="field-error" id="email-error">{fieldErrors.email}</span>
            )}
          </div>

          <div className="field">
            <label htmlFor="password">Password</label>
            <input
              id="password"
              name="password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              disabled={pending}
              aria-invalid={Boolean(fieldErrors.password)}
              aria-describedby={fieldErrors.password ? 'password-error' : undefined}
            />
            {fieldErrors.password && (
              <span className="field-error" id="password-error">{fieldErrors.password}</span>
            )}
          </div>

          <button type="submit" disabled={pending}>
            {pending ? 'Signing in' : 'Sign in'}
          </button>
        </form>
      </div>
    </main>
  )
}
