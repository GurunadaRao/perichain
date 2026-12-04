import { useState } from 'react'
import { signOut } from '../state/session.js'

// The API exposes verification_status, status and can_transact. It does not
// expose per-channel verification booleans, so only report a channel when the
// exposed fields make it certain.
function unverifiedChannel(profile) {
  if (profile.verification_status === 'PENDING') return 'Phone is unverified.'
  if (
    profile.status === 'ACTIVE' &&
    profile.verification_status === 'PHONE_VERIFIED' &&
    profile.can_transact === false
  ) {
    return 'Email is unverified.'
  }
  return null
}

export default function HomePage({ profile, onSignedOut }) {
  const [busy, setBusy] = useState(false)
  const notice = unverifiedChannel(profile)

  async function handleSignOut() {
    if (busy) return
    setBusy(true)
    try {
      await signOut()
    } finally {
      setBusy(false)
      onSignedOut()
    }
  }

  return (
    <main className="page">
      <div className="card">
        <h1 className="title">Account</h1>

        <dl className="identity">
          <div>
            <dt>Email</dt>
            <dd>{profile.email}</dd>
          </div>
          <div>
            <dt>Name</dt>
            <dd>{profile.full_name}</dd>
          </div>
          <div>
            <dt>Role</dt>
            <dd>{profile.role}</dd>
          </div>
          <div>
            <dt>Tenant</dt>
            <dd>{profile.tenant_id}</dd>
          </div>
        </dl>

        {notice && <p className="notice">{notice}</p>}

        <button type="button" className="secondary" disabled={busy} onClick={handleSignOut}>
          {busy ? 'Signing out' : 'Sign out'}
        </button>
      </div>
    </main>
  )
}
