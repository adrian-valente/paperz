/** Root layout placeholder. Owned by T9, which replaces it with the real app shell. */
import { Link, Outlet } from "@tanstack/react-router";

const NAV = [
  { to: "/library", label: "Library" },
  { to: "/queue", label: "Queue" },
  { to: "/needs-pdf", label: "Needs PDF" },
  { to: "/settings", label: "Settings" },
] as const;

export function RootLayout() {
  return (
    <div className="flex min-h-screen">
      <nav className="flex w-48 flex-col gap-2 border-r p-4">
        <span className="mb-4 text-lg font-bold">paperz</span>
        {NAV.map((item) => (
          <Link key={item.to} to={item.to} className="[&.active]:font-semibold">
            {item.label}
          </Link>
        ))}
      </nav>
      <main className="flex-1 p-6">
        <Outlet />
      </main>
    </div>
  );
}
