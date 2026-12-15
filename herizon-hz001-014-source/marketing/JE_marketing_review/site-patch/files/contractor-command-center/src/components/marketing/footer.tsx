import Link from "next/link";

export function MarketingFooter() {
  const year = new Date().getFullYear();
  return (
    <footer className="border-t border-[color:var(--border-subtle)] bg-[color:var(--surface-0)]">
      <div className="mx-auto grid max-w-[var(--container-default)] gap-10 px-4 py-12 sm:px-6 sm:py-16 lg:grid-cols-[1.4fr_repeat(4,minmax(0,1fr))] lg:px-8">
        <div>
          <Link href="/" className="flex items-center gap-2 font-bold tracking-tight">
            <span
              aria-hidden
              className="inline-block h-6 w-6 rounded-md"
              style={{ backgroundImage: "var(--gradient-brand)" }}
            />
            <span className="text-[color:var(--text-strong)]">
              <span className="text-gradient-brand">JE Horizon</span> Desk
            </span>
          </Link>
          <p className="mt-3 max-w-sm text-sm text-[color:var(--text-muted)]">
            Job desk behind a managed AI receptionist. A product of{" "}
            <a className="underline-offset-4 hover:underline" href="https://jehorizon.com" target="_blank" rel="noreferrer">
              J.E. Herizon LLC
            </a>{" "}
            (DBA JE Horizon). Founders the JE Horizon founders.
          </p>
          <p className="mt-6 text-xs text-[color:var(--text-subtle)]">
            1930 Club Pond Rd #1061, Raeford, NC · support@jehorizon.com
          </p>
        </div>

        <FooterColumn title="The pair" items={[
          { label: "JE Horizon Line", href: "https://leadrescue.jehorizon.com", external: true },
          { label: "JE Horizon Desk", href: "/" },
          { label: "Shared pricing", href: "/pricing" },
        ]} />

        <FooterColumn title="Product" items={[
          { label: "Pricing", href: "/pricing" },
          { label: "Docs", href: "/docs" },
          { label: "Sign in", href: "/dashboard" },
          { label: "Join waitlist", href: "/signup" },
        ]} />

        <FooterColumn title="Company" items={[
          { label: "About", href: "/about" },
          { label: "Contact", href: "/contact" },
          { label: "JE Horizon", href: "https://jehorizon.com", external: true },
        ]} />

        <FooterColumn title="Legal" items={[
          { label: "Terms", href: "/legal/terms" },
          { label: "Privacy", href: "/legal/privacy" },
          { label: "DPA", href: "/legal/dpa" },
          { label: "support@jehorizon.com", href: "mailto:support@jehorizon.com", external: true },
        ]} />
      </div>

      <div className="border-t border-[color:var(--border-subtle)]">
        <div className="mx-auto flex max-w-[var(--container-default)] flex-col items-start justify-between gap-2 px-4 py-5 text-xs text-[color:var(--text-subtle)] sm:flex-row sm:items-center sm:px-6 lg:px-8">
          <span>© {year} JE Horizon LLC · Built sovereign in North Carolina</span>
          <div className="flex gap-3">
            <a className="hover:text-[color:var(--text-default)]" href="https://huggingface.co/Qovaryx" target="_blank" rel="noreferrer">
              Hugging Face
            </a>
            <a className="hover:text-[color:var(--text-default)]" href="https://discord.gg/PtuHZDv5ju" target="_blank" rel="noreferrer">
              Discord
            </a>
            <a className="hover:text-[color:var(--text-default)]" href="https://github.com/thron-j" target="_blank" rel="noreferrer">
              GitHub
            </a>
          </div>
        </div>
      </div>
    </footer>
  );
}

function FooterColumn({
  title,
  items,
}: {
  title: string;
  items: Array<{ label: string; href: string; external?: boolean }>;
}) {
  return (
    <div>
      <h5 className="mb-3 text-[0.7rem] font-semibold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--text-muted)]">
        {title}
      </h5>
      <ul className="space-y-2 text-sm">
        {items.map((item) =>
          item.external ? (
            <li key={item.href}>
              <a href={item.href} target="_blank" rel="noreferrer" className="text-[color:var(--text-default)] hover:text-[color:var(--accent)]">
                {item.label}
              </a>
            </li>
          ) : (
            <li key={item.href}>
              <Link href={item.href} className="text-[color:var(--text-default)] hover:text-[color:var(--accent)]">
                {item.label}
              </Link>
            </li>
          ),
        )}
      </ul>
    </div>
  );
}
