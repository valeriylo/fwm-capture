import { Navigate, Route, Routes } from 'react-router-dom'
import { Layout } from './components/Layout'
import { BuildPage } from './pages/BuildPage'
import { CapturePage } from './pages/CapturePage'
import { ScanPage } from './pages/ScanPage'
import { ConnectionPage } from './pages/ConnectionPage'
import { ViewerPage } from './pages/ViewerPage'
import { ExportPage } from './pages/ExportPage'
import { CalibrationPage } from './pages/CalibrationPage'
import { DarkCurrentPage } from './pages/DarkCurrentPage'

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<Layout />}>
        <Route index element={<Navigate to="scan" replace />} />
        <Route path="connection" element={<ConnectionPage />} />
        <Route path="capture" element={<CapturePage />} />
        <Route path="scan" element={<ScanPage />} />
        <Route path="calibration" element={<CalibrationPage />} />
        <Route path="dark-current" element={<DarkCurrentPage />} />
        <Route path="build" element={<BuildPage />} />
        <Route path="viewer" element={<ViewerPage />} />
        <Route path="viewer/export" element={<ExportPage />} />
        <Route path="stream" element={<Navigate to="/capture" replace />} />
      </Route>
    </Routes>
  )
}
