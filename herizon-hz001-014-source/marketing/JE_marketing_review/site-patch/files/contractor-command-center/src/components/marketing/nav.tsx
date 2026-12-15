"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Menu, X } from "lucide-react";
import { useState } from "react";
import { ButtonLink } from "@/components/ui/button";
import { cn } from "@/lib/utils";

type NavLink = { href: string; label: string; external?: boolean };

const links: NavLink[] = [
  { href: "/pricing", label: "Pricing" },
  { href: "https://leadrescue.jehorizon.com", label: "JE Horizon Line", external: true },
  { href: "/docs", label: "Docs" },
  { href: "/about", label: "About" },
  { href: "/contact", label: "Contact" },
];

export function MarketingNav() {
  const [open, setOpen] = useState(false);
  const pathname = usePathname();

  return (
    <header className="sticky top-0 z-40 border-b border-[color:var(--border-subtle)] bg-[color:var(--surface-0)]/85 backdrop-blur">
      <div className="border-b border-[color:var(--border-subtle)] bg-[color:var(--surface-inverse)] text-xs font-semibold text-slate-300">
        <div className="mx-auto flex max-w-[var(--container-default)] flex-wrap items-center gap-3 px-4 py-2 sm:px-6 lg:px-8">
          <a href="https://jehorizon.com" className="text-slate-400 hover:text-white">
            JE Horizon
          </a>
          <span className="text-slate-600">·</span>
          <a href="https://leadrescue.jehorizon.com" className="text-slate-300 hover:text-white">
            JE Horizon Line
          </a>
          <span className="text-slate-600">/</span>
          <span className="text-white">JE Horizon Desk</span>
        </div>
      </div>
      <div className="mx-auto flex h-16 max-w-[var(--container-default)] items-center justify-between gap-6 px-4 sm:px-6 lg:px-8">
        <Link href="/" className="flex items-center gap-2 font-bold tracking-tight">
          <span
            aria-hidden
            className="inline-block h-7 w-7 rounded-lg"
            style={{ backgroundImage: "var(--gradient-brand)" }}
          />
          <span className="text-base">
            <span className="text-gradient-brand">Command</span>
            <span className="text-[color:var(--text-strong)]"> Center</span>
          </span>
        </Link>

        <nav className="hidden items-center gap-1 md:flex" aria-label="Primary">
          {links.map((link) => {
            const external = Boolean(link.external);
            const active = !external && (pathname === link.href || pathname.startsWith(`${link.href}/`));
            const cls = cn(
              "rounded-md px-3 py-1.5 text-sm font-medium text-[color:var(--text-muted)] transition-colors hover:bg-[color:var(--surface-2)] hover:text-[color:var(--text-strong)]",
              active && "text-[color:var(--text-strong)]",
            );
            if (external) {
              return (
                <a key={link.href} href={link.href} className={cls}>
                  {link.label}
                </a>
              );
            }
            return (
              <Link key={link.href} href={link.href} className={cls}>
                {link.label}
              </Link>
            );
          })}
        </nav>

        <div className="hidden items-center gap-2 md:flex">
          <ButtonLink href="/dashboard" variant="ghost" size="sm">
            Sign in
          </ButtonLink>
          <ButtonLink href="/signup" variant="gradient" size="sm">
            Join waitlist
          </ButtonLink>
        </div>

        <button
          type="button"
          aria-label="Toggle menu"
          aria-expanded={open}
          className="inline-flex h-9 w-9 items-center justify-center rounded-md text-[color:var(--text-muted)] hover:bg-[color:var(--surface-2)] md:hidden"
          onClick={() => setOpen((o) => !o)}
        >
          {open ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
        </button>
      </div>

      {open ? (
        <nav
          className="border-t border-[color:var(--border-subtle)] bg-[color:var(--surface-0)] md:hidden"
          aria-label="Mobile primary"
        >
          <div className="mx-auto max-w-[var(--container-default)] space-y-1 px-4 py-3">
            {links.map((link) => {
              const external = Boolean(link.external);
              const cls = "block rounded-md px-3 py-2 text-sm font-medium text-[color:var(--text-default)] hover:bg-[color:var(--surface-2)]";
              if (external) {
                return (
                  <a key={link.href} href={link.href} className={cls} onClick={() => setOpen(false)}>
                    {link.label}
                  </a>
                );
              }
              return (
                <Link key={link.href} href={link.href} className={cls} onClick={() => setOpen(false)}>
                  {link.label}
                </Link>
              );
            })}
            <div className="flex gap-2 pt-2">
              <ButtonLink href="/dashboard" variant="secondary" size="sm" className="flex-1">
                Sign in
              </ButtonLink>
              <ButtonLink href="/signup" variant="gradient" size="sm" className="flex-1">
                Join waitlist
              </ButtonLink>
            </div>
          </div>
        </nav>
      ) : null}
    </header>
  );
}
