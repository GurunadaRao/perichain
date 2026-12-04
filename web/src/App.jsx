import { useState } from 'react'
import HomePage from './pages/HomePage.jsx'
import LoginPage from './pages/LoginPage.jsx'

export default function App() {
  const [profile, setProfile] = useState(null)

  return profile ? (
    <HomePage profile={profile} onSignedOut={() => setProfile(null)} />
  ) : (
    <LoginPage onSignedIn={setProfile} />
  )
}
