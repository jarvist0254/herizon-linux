import type { Metadata } from "next";
import Link from "next/link";
import {
  ArrowRight,
  BarChart3,
  Bot,
  CalendarDays,
  Check,
  Clock3,
  FileText,
  Inbox,
  Layers,
  MessageSquareText,
  Receipt,
  Sparkles,
  Wrench,
} from "lucide-react";
import { LEADRESCUE_EXTERNAL_CARD, TIER_DISPLAY, type CCCTier } from "@/lib/billing";
import { currency } from "@/lib/utils";

export const metadata: Metadata = {
  title: "JE Horizon Desk — waitlist | JE Horizon",
  description:
    "The operations desk for a managed AI receptionist. Capture, quote, schedule, and invoice — with you in the loop. Waitlist open. Pairs with JE Horizon Line.",
  alternates: { canonical: "/" },
  openGraph: {
    title: "JE Horizon Desk — waitlist",
    description:
      "Job desk for HVAC, plumbing, roofing, and trades. AI drafts; you approve. Waitlist open while JE Horizon Line’s phone number clears carriers.",
    url: "https://cmd.jehorizon.com/",
    type: "website",
  },
};

const trustPills = [
  "Waitlist — not a public trial",
  "AI drafts; you approve",
  "Pairs with JE Horizon Line receptionist",
];

const stats = [
  { value: "21×", label: "more likely to qualify a lead in 5 min vs 30 (InsideSales, 2007)" },
  { value: "42 hrs", label: "average first reply among firms that responded (HBR, 2011)" },
  { value: "23%", label: "of audited US firms never answered the test lead (HBR, 2011)" },
  { value: "85%", label: "of callers who hit voicemail do not call back (BIA/Kelsey)" },
];

const howItWorks = [
  {
    step: "01",
    icon: Inbox,
    title: "Receive lead",
    desc: "Web form, missed call, SMS, email, or Facebook lead form — every channel becomes a structured record automatically.",
  },
  {
    step: "02",
    icon: Bot,
    title: "AI qualifies + drafts a quote",
    desc: "Service classification, urgency scoring, and a contractor-tone reply in under 60 seconds. AI also drafts the line items — never sends without approval.",
  },
  {
    step: "03",
    icon: Check,
    title: "Owner approves and books",
    desc: "One tap to approve the quote, book the slot, and trigger the follow-up sequence. The job tracks itself through invoice.",
  },
];

const features = [
  { icon: Inbox, title: "Lead Pipeline", desc: "Unified inbox for web forms, SMS, email, social, and missed-call replies." },
  { icon: Bot, title: "AI Qualification", desc: "Classify, score urgency, and draft the next-best question — in under 60 seconds." },
  { icon: CalendarDays, title: "Smart Scheduling", desc: "Internal scheduling that respects business hours, technician routing, and service area." },
  { icon: FileText, title: "Quote Builder", desc: "AI drafts line items from the conversation transcript. You approve before send." },
  { icon: MessageSquareText, title: "Follow-Up Engine", desc: "Sequenced nurture for no-response, quote-not-accepted, and review requests." },
  { icon: Layers, title: "Job Dashboard", desc: "Kanban with every operational object linked: customer, address, quote, invoice, notes, photos." },
  { icon: Receipt, title: "Invoice Support", desc: "Draft invoices, status tracking, and payment reminders ready to ship after the job." },
  { icon: BarChart3, title: "Business Analytics", desc: "Source performance, response time, close rate, and revenue at risk — not vanity charts." },
];

const tierOrder: CCCTier[] = ["starter", "pro", "rescue_plus", "bundle_pro"];

const comparison = [
  { feature: "Role", ccc: "Job desk + AI drafts", servicetitan: "Full FSM", jobber: "FSM", housecall: "FSM", podium: "Inbox + reviews" },
  { feature: "Published entry price (2026)", ccc: "$29 waitlist", servicetitan: "Quote (~$245+/tech)", jobber: "$29–$49/user", housecall: "$59–$79/user", podium: "Quote (~$399 Core)" },
  { feature: "AI receptionist (missed call → text)", ccc: "via JE Horizon Line", servicetitan: "add-on", jobber: "limited", housecall: "limited", podium: "AI Employee add-on" },
  { feature: "Quote drafts from transcript", ccc: "yes, you send", servicetitan: "estimates", jobber: "quotes", housecall: "quotes", podium: "—" },
  { feature: "Fleet GPS / inventory", ccc: "—", servicetitan: "yes", jobber: "GPS", housecall: "GPS add-on", podium: "—" },
  { feature: "Native Jobber / Titan sync", ccc: "not yet", servicetitan: "n/a", jobber: "n/a", housecall: "n/a", podium: "200+ apps" },
];

const faq = [
  { q: "Can I start a trial today?", a: "Not a public trial. Join the waitlist. We onboard shops in small batches while JE Horizon Line’s US toll-free number finishes carrier verification. Existing testers still sign in at /login." },
  { q: "How much will it cost?", a: "Same ladder as JE Horizon Line. CCC Starter $29/mo, CCC Pro $49/mo. Rescue+ $49 (both Starters). Pro Bundle $79 (both Pros). JE Horizon Line alone $29 SMS / $49 voice+photos. Waitlist — we bill only after you accept a seat." },
  { q: "Is this fully autonomous?", a: "No. That was oversold. AI drafts replies and quotes. You approve before a customer sees a price or a booked tech. Emergencies escalate to the owner." },
  { q: "Do you use your own models?", a: "JE Horizon Line and CCC are hosted services we operate. We generate caller and desk copy on our stack. We do not train on your customer records. Qovaryx is the local-weight trading product. Local Intelligence and the Linux AI distro are coming soon." },
  { q: "Where does my data live?", a: "Postgres on Fly in the US, filtered by business_id. TLS in transit. We do not sell caller or customer records." },
  { q: "Jobber / Housecall Pro / ServiceTitan?", a: "Not integrated today. Internal schedule first. Export/sync is after we have paying shops on the receptionist loop." },
  { q: "How does support work?", a: "Email support@jehorizon.com. A person replies on business days. No phone tree." },
];

export default function MarketingHomePage() {
  return (
    <>
      <HeroSection />
      <StatStrip />
      <PairBand />
      <HowItWorks />
      <FeatureGrid />
      <PricingSection />
      <ComparisonTable />
      <FAQSection />
      <CtaSection />
    </>
  );
}

function HeroSection() {
  return (
    <section className="relative overflow-hidden border-b border-[color:var(--border-subtle)]">
      <div
        aria-hidden
        className="pointer-events-none absolute inset-x-0 top-0 -z-10 h-[480px] opacity-[0.08]"
        style={{ background: "var(--gradient-brand)" }}
      />
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 -z-10"
        style={{
          backgroundImage:
            "radial-gradient(circle at 1px 1px, rgba(15,20,40,0.06) 1px, transparent 0)",
          backgroundSize: "32px 32px",
          maskImage: "linear-gradient(to bottom, black, transparent 80%)",
        }}
      />
      <div className="mx-auto grid max-w-[var(--container-default)] gap-12 px-4 py-20 sm:px-6 lg:grid-cols-[1.15fr_.85fr] lg:py-28 lg:px-8">
        <div>
          <span className="inline-flex items-center gap-2 rounded-full border border-[color:var(--border-default)] bg-[color:var(--surface-0)] px-3 py-1 text-xs font-semibold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--text-muted)] shadow-[var(--shadow-xs)]">
            <Sparkles className="h-3.5 w-3.5 text-[color:var(--brand-violet)]" aria-hidden />
            Waitlist · desk for your AI receptionist
          </span>
          <h1 className="mt-6 text-4xl font-bold leading-[1.04] tracking-[var(--tracking-tighter)] text-[color:var(--text-strong)] sm:text-5xl lg:text-6xl">
            The job desk behind
            <br />
            a receptionist you{" "}
            <span className="text-gradient-brand">actually manage</span>.
          </h1>
          <p className="mt-5 max-w-xl text-lg leading-relaxed text-[color:var(--text-muted)]">
            JE Horizon Line answers the missed call. <strong>JE Horizon Desk</strong> is where you
            run the rest: qualify, quote, schedule, invoice. AI drafts. You approve
            before anything goes to a customer. Public signup is closed — join the waitlist. HVAC,
            plumbing, roofing, electrical, restoration, remodeling, landscaping.
          </p>

          <div className="mt-8 flex flex-wrap items-center gap-3">
            <Link
              href="/signup"
              className="inline-flex h-12 items-center gap-2 rounded-md px-6 text-sm font-semibold text-white shadow-[var(--shadow-md)] transition-all hover:-translate-y-0.5 hover:shadow-[var(--shadow-lg)]"
              style={{ backgroundImage: "var(--gradient-brand)" }}
            >
              Join the waitlist
              <ArrowRight className="h-4 w-4" />
            </Link>
            <Link
              href="/pricing"
              className="inline-flex h-12 items-center rounded-md border border-[color:var(--border-default)] bg-[color:var(--surface-0)] px-6 text-sm font-semibold text-[color:var(--text-strong)] transition-colors hover:border-[color:var(--border-strong)] hover:bg-[color:var(--surface-2)]"
            >
              See pricing
            </Link>
          </div>

          <ul className="mt-10 flex flex-wrap gap-x-5 gap-y-2 text-xs text-[color:var(--text-muted)]">
            {trustPills.map((label) => (
              <li key={label} className="inline-flex items-center gap-1.5 rounded-full border border-[color:var(--border-default)] bg-[color:var(--surface-0)] px-3 py-1.5">
                <span
                  aria-hidden
                  className="inline-block h-1.5 w-1.5 rounded-full"
                  style={{ background: "var(--gradient-brand)" }}
                />
                {label}
              </li>
            ))}
          </ul>
        </div>

        <div className="relative">
          <div className="rounded-2xl border border-[color:var(--border-default)] bg-[color:var(--surface-0)] p-5 shadow-[var(--shadow-lg)]">
            <div className="flex items-center justify-between border-b border-[color:var(--border-subtle)] pb-3">
              <span className="text-[0.7rem] font-semibold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--text-muted)]">
                Example loop — not live customer data
              </span>
              <span className="inline-flex items-center gap-1.5 text-xs text-[color:var(--text-muted)]">
                Product walkthrough
              </span>
            </div>
            <ol className="mt-3 space-y-2">
              {[
                { t: "New lead", b: "Chimney leak after storm · website" },
                { t: "AI replied in 41s", b: "Confirmed active leak, asked for address" },
                { t: "Slot booked", b: "Tomorrow 2pm · Andre Miles" },
                { t: "Quote drafted", b: "$1,957 · 2 line items · awaiting approval" },
                { t: "Follow-up scheduled", b: "24h after send if no response" },
              ].map((step, i) => (
                <li
                  key={step.t}
                  className="flex items-start gap-3 rounded-lg border border-[color:var(--border-subtle)] bg-[color:var(--surface-1)] p-3"
                >
                  <span
                    className="flex h-6 w-6 flex-none items-center justify-center rounded-full text-[0.7rem] font-bold text-white"
                    style={{ backgroundImage: "var(--gradient-brand)" }}
                  >
                    {i + 1}
                  </span>
                  <div className="min-w-0">
                    <div className="text-sm font-semibold text-[color:var(--text-strong)]">{step.t}</div>
                    <div className="truncate text-xs text-[color:var(--text-muted)]">{step.b}</div>
                  </div>
                </li>
              ))}
            </ol>
            <div className="mt-4 flex items-center justify-between rounded-lg bg-[color:var(--surface-2)] px-3 py-2 text-xs text-[color:var(--text-muted)]">
              <span className="inline-flex items-center gap-1.5">
                <Clock3 className="h-3.5 w-3.5" />
                You stay in the loop
              </span>
              <span className="font-semibold text-[color:var(--text-strong)]">Approve before send</span>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}

function StatStrip() {
  return (
    <section className="border-b border-[color:var(--border-subtle)] bg-[color:var(--surface-1)]">
      <div className="mx-auto grid max-w-[var(--container-default)] gap-6 px-4 py-10 sm:grid-cols-4 sm:px-6 lg:px-8">
        {stats.map((s) => (
          <div key={s.label}>
            <div className="text-3xl font-bold tracking-[var(--tracking-tight)] text-[color:var(--text-strong)] sm:text-4xl">
              {s.value}
            </div>
            <div className="mt-1 text-sm text-[color:var(--text-muted)]">{s.label}</div>
          </div>
        ))}
      </div>
    </section>
  );
}

function PairBand() {
  return (
    <section
      id="pair"
      className="border-b border-[color:var(--border-subtle)] bg-[color:var(--surface-1)]"
    >
      <div className="mx-auto max-w-[var(--container-default)] px-4 py-20 sm:px-6 lg:px-8">
        <div className="text-[0.7rem] font-semibold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--brand-violet)]">
          The pair
        </div>
        <h2 className="mt-2 max-w-3xl text-3xl font-bold tracking-[var(--tracking-tight)] sm:text-4xl">
          JE Horizon Line is the receptionist. JE Horizon Desk is the desk.
        </h2>
        <p className="mt-3 max-w-2xl text-base text-[color:var(--text-muted)]">
          Same company, same waitlist, same $29 / $49 ladder. Missed-call text-back lives on JE Horizon Line.
          Quotes, jobs, and follow-ups live here. AI drafts; you approve.
        </p>
        <div className="mt-10 grid gap-4 md:grid-cols-2">
          <a
            href="https://leadrescue.jehorizon.com"
            className="group rounded-xl border border-[color:var(--border-default)] bg-[color:var(--surface-0)] p-6 shadow-[var(--shadow-sm)] transition-all hover:-translate-y-0.5 hover:border-[color:var(--accent)] hover:shadow-[var(--shadow-md)]"
          >
            <div className="text-[0.65rem] font-bold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--text-muted)]">
              Receptionist
            </div>
            <h3 className="mt-3 text-xl font-semibold">
              <span className="text-gradient-brand">Lead</span> Rescue
            </h3>
            <p className="mt-2 text-sm leading-relaxed text-[color:var(--text-muted)]">
              Missed-call SMS text-back. Starter $29 · Pro $49. Waitlist until the US number is live.
            </p>
            <span className="mt-5 inline-flex text-sm font-semibold text-[color:var(--brand-violet)] group-hover:underline">
              Open JE Horizon Line →
            </span>
          </a>
          <div className="rounded-xl border border-[color:var(--brand-violet-soft)] bg-[color:var(--surface-0)] p-6 shadow-[var(--shadow-sm)] ring-1 ring-[color:var(--brand-violet-soft)]/40">
            <div className="text-[0.65rem] font-bold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--text-muted)]">
              Desk · you are here
            </div>
            <h3 className="mt-3 text-xl font-semibold">
              <span className="text-gradient-brand">JE Horizon</span> Desk
            </h3>
            <p className="mt-2 text-sm leading-relaxed text-[color:var(--text-muted)]">
              Inbox, quote drafts, schedule, invoices. Starter $29 · Pro $49. Bundles Rescue+ $49 / Pro Bundle $79.
            </p>
            <Link
              href="/signup"
              className="mt-5 inline-flex text-sm font-semibold text-[color:var(--brand-violet)] hover:underline"
            >
              Join the waitlist →
            </Link>
          </div>
        </div>
      </div>
    </section>
  );
}

function HowItWorks() {
  return (
    <section id="how-it-works" className="mx-auto max-w-[var(--container-default)] px-4 py-24 sm:px-6 lg:px-8">
      <div className="max-w-2xl">
        <div className="text-[0.7rem] font-semibold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--brand-violet)]">
          How it works
        </div>
        <h2 className="mt-2 text-3xl font-bold tracking-[var(--tracking-tight)] sm:text-4xl">
          Three steps. You stay the manager.
        </h2>
        <p className="mt-3 text-base text-[color:var(--text-muted)]">
          The receptionist captures. The desk organizes. Nothing bills a customer until you tap approve.
        </p>
      </div>
      <ol className="mt-12 grid gap-4 md:grid-cols-3">
        {howItWorks.map((s) => (
          <li
            key={s.step}
            className="relative rounded-xl border border-[color:var(--border-default)] bg-[color:var(--surface-0)] p-6 shadow-[var(--shadow-sm)]"
          >
            <div className="flex items-center gap-3">
              <span
                aria-hidden
                className="text-3xl font-bold tracking-tighter"
                style={{
                  backgroundImage: "var(--gradient-brand)",
                  WebkitBackgroundClip: "text",
                  backgroundClip: "text",
                  color: "transparent",
                }}
              >
                {s.step}
              </span>
              <s.icon className="h-5 w-5 text-[color:var(--brand-violet)]" aria-hidden />
            </div>
            <h3 className="mt-4 text-lg font-semibold">{s.title}</h3>
            <p className="mt-2 text-sm leading-relaxed text-[color:var(--text-muted)]">{s.desc}</p>
          </li>
        ))}
      </ol>
    </section>
  );
}

function FeatureGrid() {
  return (
    <section id="features" className="border-y border-[color:var(--border-subtle)] bg-[color:var(--surface-1)]">
      <div className="mx-auto max-w-[var(--container-default)] px-4 py-24 sm:px-6 lg:px-8">
        <div className="max-w-2xl">
          <div className="text-[0.7rem] font-semibold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--brand-violet)]">
            Features
          </div>
          <h2 className="mt-2 text-3xl font-bold tracking-[var(--tracking-tight)] sm:text-4xl">
            Everything that should be automatic, finally is.
          </h2>
        </div>
        <div className="mt-12 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {features.map((f) => (
            <div
              key={f.title}
              className="rounded-xl border border-[color:var(--border-default)] bg-[color:var(--surface-0)] p-5 transition-all hover:-translate-y-0.5 hover:border-[color:var(--accent)] hover:shadow-[var(--shadow-md)]"
            >
              <div
                aria-hidden
                className="flex h-10 w-10 items-center justify-center rounded-lg text-[color:var(--brand-violet)]"
                style={{ background: "var(--gradient-brand-soft)" }}
              >
                <f.icon className="h-5 w-5" />
              </div>
              <h3 className="mt-4 text-base font-semibold">{f.title}</h3>
              <p className="mt-1.5 text-sm leading-relaxed text-[color:var(--text-muted)]">{f.desc}</p>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}

function PricingSection() {
  return (
    <section id="pricing" className="mx-auto max-w-[var(--container-default)] px-4 py-24 sm:px-6 lg:px-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="max-w-2xl">
          <div className="text-[0.7rem] font-semibold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--brand-violet)]">
            Pricing
          </div>
          <h2 className="mt-2 text-3xl font-bold tracking-[var(--tracking-tight)] sm:text-4xl">
            Pick a lane. Upgrade when the loop pays for itself.
          </h2>
        </div>
        <Link
          href="/pricing"
          className="text-sm font-semibold text-[color:var(--brand-violet)] hover:underline"
        >
          Compare every feature →
        </Link>
      </div>

      <div className="mt-10 grid gap-4 lg:grid-cols-5">
        <PlanCard
          variant="external"
          label={LEADRESCUE_EXTERNAL_CARD.label}
          price={LEADRESCUE_EXTERNAL_CARD.priceMonthly}
          summary={LEADRESCUE_EXTERNAL_CARD.summary}
          features={LEADRESCUE_EXTERNAL_CARD.features.slice(0, 3)}
          ctaLabel="Visit JE Horizon Line"
          ctaHref={LEADRESCUE_EXTERNAL_CARD.externalUrl}
        />
        {tierOrder.map((tier) => {
          const t = TIER_DISPLAY[tier];
          return (
            <PlanCard
              key={tier}
              variant={t.kind === "bundle" ? "bundle" : "standalone"}
              label={t.label}
              price={t.priceMonthly}
              summary={t.summary}
              features={t.features.slice(0, 4)}
              ctaLabel="Join waitlist"
              ctaHref={`/signup?tier=${tier}`}
              badge={t.badge}
            />
          );
        })}
      </div>
    </section>
  );
}

function PlanCard({
  variant,
  label,
  price,
  summary,
  features,
  ctaLabel,
  ctaHref,
  badge,
}: {
  variant: "external" | "standalone" | "bundle";
  label: string;
  price: number;
  summary: string;
  features: string[];
  ctaLabel: string;
  ctaHref: string;
  badge?: string;
}) {
  const isBundle = variant === "bundle";
  const isExternal = variant === "external";
  return (
    <div
      className={`flex h-full flex-col rounded-xl border bg-[color:var(--surface-0)] p-5 transition-all hover:-translate-y-0.5 hover:shadow-[var(--shadow-md)] ${
        isBundle
          ? "border-[color:var(--brand-violet-soft)] ring-1 ring-[color:var(--brand-violet-soft)]/40"
          : "border-[color:var(--border-default)]"
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <span className="text-[0.65rem] font-bold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--text-muted)]">
          {isExternal ? "External" : isBundle ? "Bundle" : "Standalone"}
        </span>
        {badge ? (
          <span
            className="rounded-full px-2 py-0.5 text-[0.65rem] font-bold uppercase tracking-[var(--tracking-eyebrow)] text-white"
            style={{ backgroundImage: "var(--gradient-brand)" }}
          >
            {badge}
          </span>
        ) : null}
      </div>
      <div className="mt-3 text-base font-semibold">{label}</div>
      <div className="mt-3 text-3xl font-bold tracking-tight">
        {currency(price)}
        <span className="text-sm font-medium text-[color:var(--text-muted)]">/mo</span>
      </div>
      <p className="mt-2 text-xs leading-5 text-[color:var(--text-muted)]">{summary}</p>
      <ul className="mt-4 space-y-1.5 text-xs">
        {features.map((f) => (
          <li key={f} className="flex gap-1.5">
            <Check className="mt-0.5 h-3.5 w-3.5 flex-none text-[color:var(--success)]" />
            <span className="text-[color:var(--text-default)]">{f}</span>
          </li>
        ))}
      </ul>
      {isExternal ? (
        <a
          href={ctaHref}
          target="_blank"
          rel="noreferrer"
          className="mt-6 inline-flex h-9 items-center justify-center rounded-md border border-[color:var(--border-default)] text-xs font-semibold text-[color:var(--text-strong)] transition-colors hover:bg-[color:var(--surface-2)]"
        >
          {ctaLabel}
        </a>
      ) : (
        <Link
          href={ctaHref}
          className={`mt-6 inline-flex h-9 items-center justify-center rounded-md text-xs font-semibold transition-all ${
            isBundle
              ? "text-white shadow-sm hover:shadow-md"
              : "border border-[color:var(--border-default)] text-[color:var(--text-strong)] hover:bg-[color:var(--surface-2)]"
          }`}
          style={isBundle ? { backgroundImage: "var(--gradient-brand)" } : undefined}
        >
          {ctaLabel}
        </Link>
      )}
    </div>
  );
}

function ComparisonTable() {
  return (
    <section id="compare" className="border-y border-[color:var(--border-subtle)] bg-[color:var(--surface-1)]">
      <div className="mx-auto max-w-[var(--container-default)] px-4 py-24 sm:px-6 lg:px-8">
        <div className="max-w-2xl">
          <div className="text-[0.7rem] font-semibold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--brand-violet)]">
            vs. the field
          </div>
          <h2 className="mt-2 text-3xl font-bold tracking-[var(--tracking-tight)] sm:text-4xl">
            Cheaper. Faster. Honest about the gaps.
          </h2>
          <p className="mt-3 text-sm text-[color:var(--text-muted)]">
            CCC is not ServiceTitan. They do fleet GPS and inventory. Jobber and Housecall Pro are cheaper
            field-service suites. We are the receptionist plus a job desk you manage — not a replacement for
            a 20-truck dispatch board.
          </p>
        </div>

        <div className="mt-10 overflow-x-auto rounded-xl border border-[color:var(--border-default)] bg-[color:var(--surface-0)] shadow-[var(--shadow-sm)]">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-[color:var(--border-subtle)] bg-[color:var(--surface-1)] text-left">
                <th className="px-5 py-3 font-semibold">Feature</th>
                <th className="px-3 py-3 text-center font-semibold text-[color:var(--brand-violet)]">CCC</th>
                <th className="px-3 py-3 text-center font-semibold">ServiceTitan</th>
                <th className="px-3 py-3 text-center font-semibold">Jobber</th>
                <th className="px-3 py-3 text-center font-semibold">Housecall Pro</th>
                <th className="px-3 py-3 text-center font-semibold">Podium</th>
              </tr>
            </thead>
            <tbody>
              {comparison.map((row) => (
                <tr key={row.feature} className="border-b border-[color:var(--border-subtle)] last:border-b-0">
                  <td className="px-5 py-3 text-[color:var(--text-default)]">{row.feature}</td>
                  {(["ccc", "servicetitan", "jobber", "housecall", "podium"] as const).map((vendor) => (
                    <td key={vendor} className="px-3 py-3 text-center">
                      <ComparisonCell value={row[vendor]} highlight={vendor === "ccc"} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-4 text-xs text-[color:var(--text-subtle)]">
          Competitor prices from public pages and third-party reports, verified September 2026. Podium and
          ServiceTitan do not publish list prices — those cells are reported ranges, not invoices. Always
          confirm with the vendor.
        </p>
      </div>
    </section>
  );
}

function ComparisonCell({ value, highlight }: { value: boolean | string; highlight?: boolean }) {
  if (value === true) {
    return (
      <Check
        className={`mx-auto h-4 w-4 ${highlight ? "text-[color:var(--brand-violet)]" : "text-[color:var(--success)]"}`}
      />
    );
  }
  if (value === false) {
    return <span className="text-[color:var(--text-subtle)]">—</span>;
  }
  return <span className={`text-xs font-medium ${highlight ? "text-[color:var(--brand-violet)]" : "text-[color:var(--text-default)]"}`}>{value}</span>;
}

function FAQSection() {
  return (
    <section id="faq" className="mx-auto max-w-3xl px-4 py-24 sm:px-6">
      <div className="text-center">
        <div className="text-[0.7rem] font-semibold uppercase tracking-[var(--tracking-eyebrow)] text-[color:var(--brand-violet)]">
          FAQ
        </div>
        <h2 className="mt-2 text-3xl font-bold tracking-[var(--tracking-tight)] sm:text-4xl">
          Honest answers to the obvious questions.
        </h2>
      </div>
      <div className="mt-10 divide-y divide-[color:var(--border-subtle)] rounded-xl border border-[color:var(--border-default)] bg-[color:var(--surface-0)] shadow-[var(--shadow-sm)]">
        {faq.map((item) => (
          <details key={item.q} className="group px-5 py-4">
            <summary className="flex cursor-pointer items-center justify-between gap-4 text-sm font-semibold text-[color:var(--text-strong)] [&::-webkit-details-marker]:hidden">
              <span>{item.q}</span>
              <span
                aria-hidden
                className="flex h-6 w-6 items-center justify-center rounded-full bg-[color:var(--surface-2)] text-[color:var(--text-muted)] transition-transform group-open:rotate-45"
              >
                +
              </span>
            </summary>
            <p className="mt-3 text-sm leading-relaxed text-[color:var(--text-muted)]">{item.a}</p>
          </details>
        ))}
      </div>
    </section>
  );
}

function CtaSection() {
  return (
    <section className="border-t border-[color:var(--border-subtle)] bg-[color:var(--surface-1)]">
      <div className="mx-auto max-w-[var(--container-default)] px-4 py-20 sm:px-6 lg:px-8">
        <div
          className="overflow-hidden rounded-2xl p-10 text-center sm:p-16"
          style={{ backgroundImage: "var(--gradient-brand)" }}
        >
          <Wrench className="mx-auto h-10 w-10 text-white/80" aria-hidden />
          <h2 className="mt-4 text-3xl font-bold tracking-[var(--tracking-tight)] text-white sm:text-4xl">
            The next missed lead is the most expensive one.
          </h2>
          <p className="mx-auto mt-3 max-w-xl text-base text-white/85">
            Join the waitlist. When a seat opens, you get the desk that sits behind JE Horizon Line — the
            receptionist we run with you, not a black box.
          </p>
          <div className="mt-7 flex flex-wrap items-center justify-center gap-3">
            <Link
              href="/signup"
              className="inline-flex h-12 items-center gap-2 rounded-md bg-white px-6 text-sm font-semibold text-[color:var(--brand-violet)] shadow-[var(--shadow-md)] transition-all hover:-translate-y-0.5 hover:shadow-[var(--shadow-lg)]"
            >
              Join the waitlist
              <ArrowRight className="h-4 w-4" />
            </Link>
            <Link
              href="/contact"
              className="inline-flex h-12 items-center rounded-md border border-white/30 px-6 text-sm font-semibold text-white transition-colors hover:bg-white/10"
            >
              Talk to us
            </Link>
          </div>
        </div>
      </div>
    </section>
  );
}
