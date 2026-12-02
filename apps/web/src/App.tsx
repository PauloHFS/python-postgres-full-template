import { Navigate, Route, Routes } from 'react-router'

import { RequireAuth } from './components/RequireAuth'
import { AuthProvider } from './lib/auth'
import { PermissionsProvider } from './lib/permissions'
import { AcceptInvite } from './pages/AcceptInvite'
import { Dashboard } from './pages/Dashboard'
import { ForgotPassword } from './pages/ForgotPassword'
import { Login } from './pages/Login'
import { NotFound } from './pages/NotFound'
import { Organization } from './pages/Organization'
import { Register } from './pages/Register'
import { ResetPassword } from './pages/ResetPassword'
import { Security } from './pages/Security'
import { VerifyEmail } from './pages/VerifyEmail'

export default function App() {
  return (
    <AuthProvider>
      <PermissionsProvider>
        <Routes>
          <Route path="/" element={<Navigate to="/dashboard" replace />} />
          <Route path="/login" element={<Login />} />
          <Route path="/register" element={<Register />} />
          <Route path="/forgot-password" element={<ForgotPassword />} />
          <Route path="/reset-password" element={<ResetPassword />} />
          <Route path="/verify-email" element={<VerifyEmail />} />
          <Route path="/accept-invite" element={<AcceptInvite />} />
          <Route element={<RequireAuth />}>
            <Route path="/dashboard" element={<Dashboard />} />
            <Route path="/security" element={<Security />} />
            <Route path="/organization" element={<Organization />} />
          </Route>
          <Route path="*" element={<NotFound />} />
        </Routes>
      </PermissionsProvider>
    </AuthProvider>
  )
}
