/**
 * Header — canonical 2AM Logic bench topbar (`[Blinking Owl] 2AM LOGIC // klayout-tools`).
 */
const REPO_URL = "https://github.com/2AMLogic/klayout-tools";

const NAV = [
  { href: "/#gallery", label: "Silicon Gallery" },
  { href: "/#xray", label: "Tapeout X-Ray" },
  { href: "/#drop-gds", label: "Drop .GDS" },
];

const link =
  "font-mono text-[0.78rem] no-underline hover:text-cyan focus-visible:text-cyan focus-visible:outline-none";

export function Header() {
  return (
    <header className="w-full border-b border-border bg-night-900">
      <div className="mx-auto flex min-h-[48px] w-full max-w-[78rem] flex-wrap items-center justify-between gap-x-5 gap-y-2 px-5 py-1.5">
        <div className="flex items-center gap-2.5">
          <a className="owl-sign" href="https://2amlogic.com" aria-label="2AM Logic">
            <span className="owl-stack" aria-hidden="true">
              <img src="/owl-hero.webp" alt="" className="owl-layer" />
              <img src="/owl-hero-blink.webp" alt="" className="owl-layer owl-off" />
            </span>
          </a>
          <a className="brand-wordmark" href="https://2amlogic.com">
            2AM LOGIC
          </a>
          <span className="brand-sep" aria-hidden="true">
            //
          </span>
          <a href="/" className="instrument-id">
            klayout-tools
          </a>
        </div>

        <nav aria-label="Sections" className="flex flex-wrap items-center gap-x-4 gap-y-1">
          {NAV.map((item) => (
            <a key={item.href} href={item.href} className={`${link} text-fog-dim`}>
              {item.label}
            </a>
          ))}
          <a
            href={REPO_URL}
            target="_blank"
            rel="noopener noreferrer"
            className={`${link} rounded-[3px] border border-border bg-night px-2.5 py-0.5 text-cyan hover:border-cyan`}
          >
            GitHub ↗
          </a>
        </nav>
      </div>
    </header>
  );
}
