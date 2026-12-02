import { Activity, FlaskConical, Gauge, ListTree, Moon, Sun, Telescope } from 'lucide-react'
import { NavLink, Outlet } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { StatusDot } from '@/components/bits'
import { Button } from '@/components/ui/button'
import { useTheme } from '@/lib/theme'
import { cn } from '@/lib/utils'

const nav = [
  { to: '/', label: 'Overview', icon: Gauge, end: true },
  { to: '/incidents', label: 'Incidents', icon: ListTree },
  { to: '/laboratory', label: 'Laboratory', icon: FlaskConical },
  { to: '/evaluation', label: 'Evaluation', icon: Activity },
]

export function Layout() {
  const { theme, toggle } = useTheme()
  const health = useQuery({
    queryKey: ['health'],
    queryFn: () => fetch('/health').then((r) => r.ok),
    refetchInterval: 10_000,
    retry: false,
  })
  return (
    <div className="grid min-h-screen grid-cols-[208px_1fr] max-md:grid-cols-1">
      <aside className="sticky top-0 flex h-screen flex-col border-r bg-sidebar max-md:static max-md:h-auto max-md:flex-row max-md:flex-wrap max-md:items-center max-md:justify-between max-md:border-b max-md:border-r-0">
        <div className="flex items-center gap-2 px-4 py-4">
          <Telescope className="size-[18px] text-[var(--accent-line)]" aria-hidden />
          <span className="text-[15px] font-semibold tracking-tight">Traceback</span>
        </div>
        <nav aria-label="Primary" className="flex flex-1 flex-col gap-0.5 px-2 max-md:order-last max-md:w-full max-md:flex-none max-md:flex-row max-md:overflow-x-auto max-md:pb-2">
          {nav.map(({ to, label, icon: Icon, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              className={({ isActive }) =>
                cn(
                  'flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-2',
                  isActive && 'bg-accent font-medium text-foreground',
                )
              }
            >
              <Icon className="size-4" aria-hidden /> {label}
            </NavLink>
          ))}
        </nav>
        <div className="flex items-center justify-between gap-2 border-t p-3 max-md:border-0 max-md:py-2">
          <span className="flex items-center gap-2 text-muted-foreground" title="API health">
            <StatusDot tone={health.data ? 'ok' : health.isLoading ? 'idle' : 'bad'} />
            {health.data ? 'API online' : health.isLoading ? 'Connecting' : 'API offline'}
          </span>
          <Button variant="ghost" size="icon-sm" onClick={toggle} aria-label={`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`}>
            {theme === 'dark' ? <Sun className="size-4" /> : <Moon className="size-4" />}
          </Button>
        </div>
      </aside>
      <main className="min-w-0">
        <Outlet />
      </main>
    </div>
  )
}
