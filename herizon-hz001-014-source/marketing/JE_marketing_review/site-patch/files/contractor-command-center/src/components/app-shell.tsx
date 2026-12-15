"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  ArrowLeft,
  Bell,
  Bot,
  BriefcaseBusiness,
  CalendarDays,
  ChevronDown,
  ClipboardList,
  CreditCard,
  FileText,
  Home,
  Inbox,
  LogOut,
  MessageSquareText,
  Receipt,
  Search,
  Settings,
  User,
  Users,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { cn } from "@/lib/utils";

const nav = [
  { href: "/dashboard", label: "Dashboard", icon: Home },
  { href: "/leads", label: "Leads", icon: Inbox },
  { href: "/conversations", label: "Conversations", icon: MessageSquareText },
  { href: "/schedule", label: "Schedule", icon: CalendarDays },
  { href: "/quotes", label: "Quotes", icon: FileText },
  { href: "/jobs", label: "Jobs", icon: ClipboardList },
  { href: "/invoices", label: "Invoices", icon: Receipt },
  { href: "/customers", label: "Customers", icon: Users },
  { href: "/settings", label: "Settings", icon: Settings },
  { href: "/ai-rules", label: "Automations", icon: Bot },
];

type MeResponse = {
  ok: boolean;
  user?: { email?: string | null; name?: string | null };
  business?: { name?: string | null };
};

function initialsFor(name: string | null | undefined, email: string | null | undefined): string {
  const source = (name ?? email ?? "").trim();
  if (!source) return "?";
  const parts = source.split(/\s+/);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return source.slice(0, 2).toUpperCase();
}

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [menuOpen, setMenuOpen] = useState(false);
  const [me, setMe] = useState<MeResponse | null>(null);
  const [loggingOut, setLoggingOut] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    let alive = true;
    fetch("/api/auth/me", { credentials: "include" })
      .then((r) => r.ok ? r.json() : null)
      .then((data) => { if (alive && data) setMe(data); })
      .catch(() => { /* silent — header still renders */ });
    return () => { alive = false; };
  }, []);

  useEffect(() => {
    if (!menuOpen) return;
    function onDocClick(e: MouseEvent) {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMenuOpen(false);
      }
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setMenuOpen(false);
    }
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [menuOpen]);

  useEffect(() => {
    setMenuOpen(false);
  }, [pathname]);

  async function handleLogout() {
    setLoggingOut(true);
    try {
      await fetch("/api/auth/logout", { method: "POST", credentials: "include" });
    } catch { /* ignore — cookie may already be cleared */ }
    router.push("/login");
    router.refresh();
  }

  const displayName = me?.user?.name || me?.user?.email?.split("@")[0] || "Account";
  const displayEmail = me?.user?.email || "";
  const initials = initialsFor(me?.user?.name, me?.user?.email);

  return (
    <div className="min-h-screen bg-[color:var(--surface-1)] text-[color:var(--text-strong)]">
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-64 border-r border-[color:var(--border-default)] bg-[color:var(--surface-inverse)] text-[color:var(--text-inverse)] lg:flex lg:flex-col">
        <div className="flex h-16 items-center gap-3 border-b border-white/10 px-5">
          <div
            aria-hidden
            className="flex h-9 w-9 items-center justify-center rounded-lg text-white"
            style={{ backgroundImage: "var(--gradient-brand)" }}
          >
            <BriefcaseBusiness className="h-4.5 w-4.5" />
          </div>
          <div className="min-w-0">
            <div className="text-sm font-semibold tracking-tight">JE Horizon Desk</div>
            <div className="text-[0.65rem] uppercase tracking-[var(--tracking-eyebrow)] text-white/55">
              Contractor OS
            </div>
          </div>
        </div>

        <nav className="flex-1 space-y-0.5 overflow-y-auto px-3 py-4">
          {nav.map((item) => {
            const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
            const Icon = item.icon;
            return (
              <Link
                key={item.href}
                href={item.href}
                aria-current={active ? "page" : undefined}
                className={cn(
                  "group flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium text-white/75 transition-colors hover:bg-white/8 hover:text-white",
                  active && "bg-white/10 text-white",
                )}
              >
                <Icon
                  className={cn(
                    "h-4 w-4 text-white/55 transition-colors group-hover:text-white",
                    active && "text-white",
                  )}
                />
                {item.label}
              </Link>
            );
          })}
        </nav>

        <div className="border-t border-white/10 p-4">
          <Link
            href="/"
            className="flex items-center gap-2 rounded-md px-2 py-1.5 text-xs text-white/55 transition-colors hover:bg-white/8 hover:text-white"
          >
            <span className="inline-block h-1.5 w-1.5 rounded-full bg-[color:var(--success)]" aria-hidden />
            Public site
          </Link>
        </div>
      </aside>

      <div className="lg:pl-64">
        <header className="sticky top-0 z-20 border-b border-[color:var(--border-subtle)] bg-[color:var(--surface-0)]/90 backdrop-blur">
          <div className="flex h-16 items-center gap-4 px-4 sm:px-6 lg:px-8">
            <div className="relative hidden flex-1 max-w-md md:block">
              <Search
                aria-hidden
                className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[color:var(--text-subtle)]"
              />
              <input
                type="search"
                placeholder="Quick search…"
                aria-label="Quick search"
                className="h-9 w-full rounded-md border border-[color:var(--border-default)] bg-[color:var(--surface-1)] py-2 pl-9 pr-3 text-sm placeholder:text-[color:var(--text-subtle)] focus:border-[color:var(--accent)] focus:outline-none"
              />
            </div>
            <div className="ml-auto flex items-center gap-1">
              <Link
                href="/"
                className="hidden items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-semibold text-[color:var(--text-muted)] transition-colors hover:bg-[color:var(--surface-2)] hover:text-[color:var(--text-strong)] sm:inline-flex"
                title="Back to public site"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                Public site
              </Link>
              <button
                type="button"
                aria-label="Notifications"
                className="relative inline-flex h-9 w-9 items-center justify-center rounded-md text-[color:var(--text-muted)] transition-colors hover:bg-[color:var(--surface-2)] hover:text-[color:var(--text-strong)]"
              >
                <Bell className="h-4 w-4" />
                <span
                  aria-hidden
                  className="absolute right-2 top-2 h-1.5 w-1.5 rounded-full bg-[color:var(--accent)]"
                />
              </button>

              <div ref={menuRef} className="relative">
                <button
                  type="button"
                  onClick={() => setMenuOpen((v) => !v)}
                  aria-haspopup="menu"
                  aria-expanded={menuOpen}
                  aria-label="Account menu"
                  className="inline-flex items-center gap-2 rounded-md py-1.5 pl-1.5 pr-2 text-sm font-medium text-[color:var(--text-default)] transition-colors hover:bg-[color:var(--surface-2)]"
                >
                  <span
                    aria-hidden
                    className="flex h-7 w-7 items-center justify-center rounded-full text-xs font-semibold text-white"
                    style={{ backgroundImage: "var(--gradient-brand)" }}
                  >
                    {initials}
                  </span>
                  <span className="hidden max-w-[10rem] truncate sm:inline">{displayName}</span>
                  <ChevronDown
                    className={cn(
                      "hidden h-3.5 w-3.5 text-[color:var(--text-muted)] transition-transform sm:inline",
                      menuOpen && "rotate-180",
                    )}
                  />
                </button>

                {menuOpen ? (
                  <div
                    role="menu"
                    className="absolute right-0 top-full z-40 mt-1.5 w-64 overflow-hidden rounded-lg border border-[color:var(--border-default)] bg-[color:var(--surface-0)] shadow-lg"
                  >
                    <div className="border-b border-[color:var(--border-subtle)] px-3 py-2.5">
                      <div className="text-sm font-semibold text-[color:var(--text-strong)] truncate">
                        {displayName}
                      </div>
                      {displayEmail ? (
                        <div className="mt-0.5 text-xs text-[color:var(--text-muted)] truncate">
                          {displayEmail}
                        </div>
                      ) : null}
                      {me?.business?.name ? (
                        <div className="mt-1 text-[10px] font-semibold uppercase tracking-wider text-[color:var(--brand-violet)] truncate">
                          {me.business.name}
                        </div>
                      ) : null}
                    </div>
                    <div className="py-1">
                      <Link
                        href="/account"
                        role="menuitem"
                        className="flex items-center gap-2.5 px-3 py-2 text-sm text-[color:var(--text-default)] transition-colors hover:bg-[color:var(--surface-1)]"
                      >
                        <User className="h-4 w-4 text-[color:var(--text-muted)]" />
                        Account
                      </Link>
                      <Link
                        href="/settings"
                        role="menuitem"
                        className="flex items-center gap-2.5 px-3 py-2 text-sm text-[color:var(--text-default)] transition-colors hover:bg-[color:var(--surface-1)]"
                      >
                        <Settings className="h-4 w-4 text-[color:var(--text-muted)]" />
                        Settings
                      </Link>
                      <Link
                        href="/account#billing"
                        role="menuitem"
                        className="flex items-center gap-2.5 px-3 py-2 text-sm text-[color:var(--text-default)] transition-colors hover:bg-[color:var(--surface-1)]"
                      >
                        <CreditCard className="h-4 w-4 text-[color:var(--text-muted)]" />
                        Billing
                      </Link>
                      <Link
                        href="/docs"
                        role="menuitem"
                        className="flex items-center gap-2.5 px-3 py-2 text-sm text-[color:var(--text-default)] transition-colors hover:bg-[color:var(--surface-1)]"
                      >
                        <FileText className="h-4 w-4 text-[color:var(--text-muted)]" />
                        Docs
                      </Link>
                      <Link
                        href="/"
                        role="menuitem"
                        className="flex items-center gap-2.5 px-3 py-2 text-sm text-[color:var(--text-default)] transition-colors hover:bg-[color:var(--surface-1)] sm:hidden"
                      >
                        <ArrowLeft className="h-4 w-4 text-[color:var(--text-muted)]" />
                        Public site
                      </Link>
                    </div>
                    <div className="border-t border-[color:var(--border-subtle)] py-1">
                      <button
                        type="button"
                        role="menuitem"
                        onClick={handleLogout}
                        disabled={loggingOut}
                        className="flex w-full items-center gap-2.5 px-3 py-2 text-sm text-[color:var(--danger)] transition-colors hover:bg-[color:var(--surface-1)] disabled:opacity-50"
                      >
                        <LogOut className="h-4 w-4" />
                        {loggingOut ? "Signing out…" : "Sign out"}
                      </button>
                    </div>
                  </div>
                ) : null}
              </div>
            </div>
          </div>

          <nav
            aria-label="Sections"
            className="flex gap-1 overflow-x-auto border-t border-[color:var(--border-subtle)] px-4 py-2 lg:hidden"
          >
            {nav.map((item) => {
              const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
              const Icon = item.icon;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={cn(
                    "flex shrink-0 items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-semibold text-[color:var(--text-muted)] transition-colors",
                    active && "bg-[color:var(--surface-inverse)] text-[color:var(--text-inverse)]",
                  )}
                >
                  <Icon className="h-3.5 w-3.5" />
                  {item.label}
                </Link>
              );
            })}
          </nav>
        </header>

        <main className="px-4 py-6 sm:px-6 lg:px-8">{children}</main>
      </div>
    </div>
  );
}
