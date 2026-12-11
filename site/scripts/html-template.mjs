/**
 * Shared HTML templating for the SSR dev middleware (`vite.config.ts`) and
 * the build-time prerender pass (`scripts/prerender.mjs`) — both inject a
 * server-rendered page + its hydration data + OpenGraph/Twitter metadata into
 * a copy of the same Vite app-shell template (`index.html` in dev, the
 * client-built `dist/index.html` at build time).
 */

const DEFAULT_OG_IMAGE = "https://klayout-tools.org/og.png";

/**
 * @param {string} template Vite app-shell HTML with a `<div id="root"></div>`
 *   mount point and an entry `<script type="module">` tag already present.
 * @param {{
 *   appHtml: string,
 *   title: string,
 *   description?: string,
 *   canonicalUrl?: string,
 *   ogImage?: string,
 *   data: unknown
 * }} page
 * @returns {string}
 */
export function injectPage(
  template,
  { appHtml, title, description, canonicalUrl, ogImage, data },
) {
  let html = template;
  const escapedTitle = escapeHtml(title);
  const resolvedOgImage = ogImage || DEFAULT_OG_IMAGE;
  const escapedOgImage = escapeHtml(resolvedOgImage);

  // `[^<]*` (not `.*?`) so this can never span past an unrelated `<title>`-
  // looking substring inside an HTML comment elsewhere in the template.
  html = html.replace(/<title>[^<]*<\/title>/, `<title>${escapedTitle}</title>`);

  html = upsertMeta(html, "name", "description", description);
  html = upsertMeta(html, "property", "og:title", title);
  html = upsertMeta(html, "property", "og:description", description);
  html = upsertMeta(html, "name", "twitter:title", title);
  html = upsertMeta(html, "name", "twitter:description", description);
  html = upsertMeta(html, "property", "og:image", resolvedOgImage);
  html = upsertMeta(html, "name", "twitter:image", resolvedOgImage);

  if (canonicalUrl) {
    html = upsertMeta(html, "property", "og:url", canonicalUrl);
    const canonicalRe = /<link\s+rel="canonical"[^>]*>/;
    const canonicalTag = `<link rel="canonical" href="${escapeHtml(canonicalUrl)}" />`;
    html = canonicalRe.test(html)
      ? html.replace(canonicalRe, canonicalTag)
      : html.replace("</head>", `    ${canonicalTag}\n  </head>`);
  }

  // Only the default 1200x630 social card carries explicit og:image dimensions;
  // per-block overview renders have die-dependent aspect ratios.
  if (resolvedOgImage !== DEFAULT_OG_IMAGE) {
    html = html.replace(/\s*<meta\s+property="og:image:width"[^>]*>\n?/g, "\n");
    html = html.replace(/\s*<meta\s+property="og:image:height"[^>]*>\n?/g, "\n");
  } else if (!/property="og:image:width"/.test(html)) {
    html = html.replace(
      `content="${escapedOgImage}" />`,
      `content="${escapedOgImage}" />\n    <meta property="og:image:width" content="1200" />\n    <meta property="og:image:height" content="630" />`,
    );
  }

  html = html.replace('<div id="root"></div>', `<div id="root">${appHtml}</div>`);

  const dataScript = `<script>window.__KLT_DATA__ = ${JSON.stringify(data).replace(/</g, "\\u003c")};</script>`;
  html = html.replace("</body>", `    ${dataScript}\n  </body>`);

  return html;
}

/**
 * Replace or insert `<meta <attrName>="<attrValue>" content="...">`, or strip
 * it when `content` is empty/undefined.
 *
 * @param {string} html
 * @param {"name" | "property"} attrName
 * @param {string} attrValue
 * @param {string | undefined} content
 */
function upsertMeta(html, attrName, attrValue, content) {
  const escapedAttr = attrValue.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const re = new RegExp(`\\s*<meta\\s+${attrName}="${escapedAttr}"[^>]*>\\n?`);
  if (content) {
    const tag = `<meta ${attrName}="${attrValue}" content="${escapeHtml(content)}" />`;
    return re.test(html)
      ? html.replace(re, `\n    ${tag}\n`)
      : html.replace("</head>", `    ${tag}\n  </head>`);
  }
  return html.replace(re, "\n");
}

/** @param {string} str */
function escapeHtml(str) {
  return str
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
