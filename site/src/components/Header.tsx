/**
 * Header — shared site chrome for klayout-tools.org (rendered at the top of
 * both the index page and every per-block detail route).
 */
const REPO_URL = "https://github.com/2AMLogic/klayout-tools";

const NAV = [
  { href: "/#xray", label: "Tapeout X-Ray" },
  { href: "/#gallery", label: "Signoff Bench" },
  { href: "/#quick-start", label: "Quick start" },
  { href: "/#capabilities", label: "Capabilities" },
  { href: "/#docs", label: "Docs" },
];

const link =
  "text-sm no-underline hover:underline focus-visible:underline focus-visible:outline-none";

export function Header() {
  return (
    <header className="mx-auto flex w-full max-w-[72rem] flex-wrap items-center justify-between gap-x-6 gap-y-2 border-b border-border px-6 py-4">
      <div className="flex items-center gap-3">
        <a
          href="/"
          className="font-mono text-[0.95rem] font-semibold text-orange no-underline hover:underline focus-visible:underline focus-visible:outline-none"
        >
          klayout-tools
        </a>
        <a
          href="https://2amlogic.com"
          target="_blank"
          rel="noopener noreferrer"
          className="rounded border border-border px-1.5 py-0.5 font-mono text-[0.68rem] text-fog-dim no-underline hover:border-cyan hover:text-cyan"
        >
          2AM LOGIC
        </a>
      </div>
      <nav aria-label="Sections" className="flex flex-wrap items-center gap-x-5 gap-y-1">
        {NAV.map((item) => (
          <a key={item.href} href={item.href} className={`${link} text-fog-dim hover:text-cyan`}>
            {item.label}
          </a>
        ))}
        <a href={REPO_URL} target="_blank" rel="noopener noreferrer" className={`${link} text-cyan`}>
          GitHub
        </a>
      </nav>
    </header>
  );
}
