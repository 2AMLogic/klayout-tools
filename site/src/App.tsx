import type { Layout } from "@/data/types";
import { IndexPage } from "@/pages/IndexPage";
import { DetailPage } from "@/pages/DetailPage";
import { Header } from "@/components/Header";
import { Footer, type FooterProps } from "@/components/Footer";

/**
 * Per-route data shape injected into the prerendered HTML as
 * `window.__KLT_DATA__` (see `scripts/prerender.mjs`) and read back by
 * `entry-client.tsx` to hydrate deterministically.
 *
 * Both the index route and every per-block detail route share the `Header`
 * and `Footer` site chrome.
 */
export type PageData =
  | { page: "index"; layouts: Layout[]; footer: FooterProps }
  | { page: "detail"; layout: Layout; footer?: FooterProps };

export function App({ data }: { data: PageData }) {
  return (
    <>
      <Header />
      {data.page === "detail" ? (
        <DetailPage layout={data.layout} />
      ) : (
        <IndexPage layouts={data.layouts} />
      )}
      {data.footer && <Footer {...data.footer} />}
    </>
  );
}
