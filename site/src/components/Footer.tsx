/**
 * Footer — slim 1-line instrument footer for klayout-tools.org.
 */
export interface FooterProps {
  repoUrl: string;
  buildSha: string;
  buildUrl: string;
  year: number;
}

export function Footer({ repoUrl, buildSha, buildUrl }: FooterProps) {
  return (
    <footer className="mt-auto w-full border-t border-border bg-night-900">
      <div className="mx-auto flex w-full max-w-[78rem] flex-wrap items-center justify-between gap-x-4 gap-y-1.5 px-5 py-3 font-mono text-[0.75rem] text-fog-dim">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-fog">klayout-tools</span>
          <span>·</span>
          <span>MIT</span>
          <span>·</span>
          <span>2AM Logic</span>
          <span>·</span>
          <span>
            build{" "}
            <a
              href={buildUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="text-fog-dim underline decoration-1 underline-offset-2 hover:text-cyan focus-visible:text-cyan focus-visible:outline-none"
            >
              <code>{buildSha}</code>
            </a>
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <a
            href={`${repoUrl}/blob/main/docs/ARCHITECTURE.md`}
            target="_blank"
            rel="noopener noreferrer"
            className="text-fog-dim no-underline hover:text-cyan"
          >
            Architecture
          </a>
          <span>·</span>
          <a
            href={repoUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="text-fog-dim no-underline hover:text-cyan"
          >
            GitHub
          </a>
          <span>·</span>
          <a
            href="https://2amlogic.com"
            target="_blank"
            rel="noopener noreferrer"
            className="text-fog-dim no-underline hover:text-cyan"
          >
            2amlogic.com
          </a>
        </div>
      </div>
    </footer>
  );
}
