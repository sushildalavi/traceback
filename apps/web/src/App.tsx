import { Suspense, lazy } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter, Route, Routes } from 'react-router-dom'
import { Layout } from '@/components/Layout'
import { TooltipProvider } from '@/components/ui/tooltip'
import { EmptyState, Loading } from '@/components/bits'
import { Incidents } from '@/pages/Incidents'
import { Laboratory } from '@/pages/Laboratory'
import { Overview } from '@/pages/Overview'

const lazyPage = <K extends string>(load: () => Promise<Record<K, React.ComponentType>>, name: K) =>
  lazy(() => load().then((m) => ({ default: m[name] })))

const Evaluation = lazyPage(() => import('@/pages/Evaluation'), 'Evaluation')
const EvidenceExplorer = lazyPage(() => import('@/pages/EvidenceExplorer'), 'EvidenceExplorer')
const IncidentDetail = lazyPage(() => import('@/pages/IncidentDetail'), 'IncidentDetail')
const Investigation = lazyPage(() => import('@/pages/Investigation'), 'Investigation')

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false, staleTime: 2000 } } })

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <BrowserRouter>
          <Suspense fallback={<Loading />}>
          <Routes>
            <Route element={<Layout />}>
              <Route index element={<Overview />} />
              <Route path="incidents" element={<Incidents />} />
              <Route path="incidents/:incidentId" element={<IncidentDetail />} />
              <Route path="incidents/:incidentId/evidence" element={<EvidenceExplorer />} />
              <Route path="incidents/:incidentId/investigations/:investigationId" element={<Investigation />} />
              <Route path="laboratory" element={<Laboratory />} />
              <Route path="evaluation" element={<Evaluation />} />
              <Route path="*" element={<EmptyState title="Page not found" />} />
            </Route>
          </Routes>
          </Suspense>
        </BrowserRouter>
      </TooltipProvider>
    </QueryClientProvider>
  )
}
