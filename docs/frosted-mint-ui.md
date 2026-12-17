# Frosted mint UI spec

Written 17 December 2026. Exported from the [Frosted mint UI spec](https://claude.ai/artifact/EwJzT1RPdEzjVboeZV6cTC) doc; treat this file as the copy to implement from.

## Overview

Frosted mint restyles the Sotant frontend as white frosted-glass panels over a soft mint, sky and apricot backdrop, keeping the current teal brand. It is a visual layer only: routes, data, table behaviour and copy stay as they are. The reference mockup is artboard A on the [translucent UI directions canvas](https://claude.ai/artifact/1cydJbjBS2sdPdPnphFq8J), drawn on the item Quotes view.

Principles:

- **Glass is for containers, not content.** Panels, the header and nav pills are translucent. Text, numbers and controls inside them are always fully opaque.
- **Readability beats effect.** Data tables sit on the most opaque glass level, so a colourful blob behind them never lowers contrast.
- **Opacity carries meaning.** The current fact is solid; superseded or older evidence steps down in opacity. Nothing else fades for decoration.
- **One accent.** Teal is the only brand colour. Status colours (green, amber, blue, red) appear only in chips and small labels.
- **Calm motion.** No animated backdrop. Hover and focus changes are background and shadow shifts under 150 ms.

## Design tokens

The colour tokens keep the names `frontend/src/index.css` already uses, so most components pick up the new look without code changes. The glass, blur, radius and shadow tokens are new.

### Colour

| Token | Current | Frosted mint | Use |
| --- | --- | --- | --- |
| `--background` | #f4f7f6 | #eaf3ef | Page ground under the backdrop |
| `--foreground` | #182925 | #12302a | Body text, headings |
| `--muted-foreground` | #50645e | #40574f | Meta text, table headers, inactive nav |
| `--primary` | #195d4c | #1d6b58 | Primary button, active marks |
| `--accent-foreground` | #194c3e | #17594a | Links, active nav text |
| `--success` / `-soft` | #166039 / #e9f5ed | #166039 / rgba(22,96,57,.12) | Eligible, Approved |
| `--warning` / `-soft` | #795015 / #fff5df | #7a4d0f / rgba(214,150,40,.16) | Awaiting evidence, Waiting |
| `--info` / `-soft` (new) | none | #2b4f9a / rgba(66,110,200,.14) | Review newer reply |
| `--destructive` / `-soft` | #a4263d / #fbecef | #8f1f35 / rgba(164,38,61,.12) | Mandatory deviation, errors |
| `--border` | #d9e4df | rgba(23,89,74,.10) | Dividers inside glass |
| `--glass-edge` (new) | none | rgba(255,255,255,.8) | 1px outer edge of every glass panel |

The soft status colours become translucent so chips sit on glass without a white box around them. Link hover is #0e3d32.

### Glass levels

| Token | Fill | Blur | Used for |
| --- | --- | --- | --- |
| `--glass-faint` | white 25% | none | Oldest timeline entries |
| `--glass-subtle` | white 35–40% | 12px | Table header row, item tab bar, small chips |
| `--glass-panel` | white 55% | 22px, saturate 150% | Cards, table panel, side panels |
| `--glass-header` | white 50% | 22px, saturate 160% | Sticky app header |
| `--glass-raised` | white 75–90% | none | Active nav pill, active tab, inner tiles, hovered row |

Every glass panel also gets a top sheen: `inset 0 1px 0 rgba(255,255,255,.9)`.

### Radius and shadow

| Token | Value | Used for |
| --- | --- | --- |
| `--radius-panel` | 22px | Cards and panels |
| `--radius-tile` | 14px | Timeline items, approval tiles, primary button |
| `--radius` | 10px (unchanged) | Tabs, inputs, menus |
| `--radius-pill` | 999px | Nav pills, status chips |
| `--shadow-panel` | 0 10px 40px rgba(29,107,88,.08) | Panels; .10 on the recommendation card |
| `--shadow-primary` | 0 6px 20px rgba(29,107,88,.35) | Primary button |
| `--shadow-pill` | 0 1px 2px rgba(18,48,42,.08) | Active nav pill and tab |

### Type

- **Inter** 400, 500, 600, 700 for all UI text. Body 14px; meta 12–13px.
- **Space Grotesk** 500, 600 for the wordmark, page title (34px, 600, -0.01em tracking) and card titles (24px, 600).
- Panel headings 16px Inter 600. Table headers 12px, 600, uppercase, 0.04em tracking.
- Scores and prices use `font-variant-numeric: tabular-nums`, right aligned.
- Load both families from Google Fonts in `index.html`, or self-host them if the app must run offline.

## Backdrop and layering

The page has four layers, back to front, and each element belongs to exactly one.

1. **Ground:** `--background` #eaf3ef on `body`.
2. **Backdrop:** three blurred circles in one fixed, `aria-hidden` element behind `<main>`. They don't scroll and don't take pointer events.
    - Mint #9fe0c6, 620px, top-left at (-160px, -220px), opacity .75.
    - Sky #b9d8ff, 560px, right edge at (-120px, 120px), opacity .70.
    - Apricot #ffd9bf, 520 × 420px, bottom centre at (38%, -200px), opacity .70.
    - In the mockup each is a circle under `filter: blur(90–100px)`. In the app, draw them as soft `radial-gradient`s fading to transparent on one `position: fixed; inset: 0; z-index: -1` element. It looks the same and the browser paints it once.
3. **Glass:** the header, panels and tab bar, using the glass levels above.
4. **Content:** text, chips, buttons and inputs, all opaque, on top of the glass.

Rules:

- Never nest a blurred panel inside another blurred panel. Inner tiles use `--glass-raised` with no blur.
- Menus, popovers and dialogs use `--glass-raised` at 90% plus `--shadow-panel`, so they stay readable over any content.
- The backdrop stays the same on every page. Pages don't add their own colour blobs.

## Components

Most of the restyle lands in shared classes and components, so feature pages change little. Paths are under `frontend/src/`.

| Component | File | Frosted mint treatment |
| --- | --- | --- |
| App header | `components/AppShell.tsx` | Sticky `--glass-header`, `--glass-edge` bottom border, 64px tall. Logo tile 32px, 10px radius, teal with sheen. |
| Main nav | `components/AppShell.tsx` | Pill links (999px radius, 8 × 14px padding). Active: `--glass-raised` 75%, `--shadow-pill`, 600 weight, `--accent-foreground`. |
| Persona select | `components/AppShell.tsx` | 36px tall, white 60%, 1px border rgba(23,89,74,.25), 10px radius. |
| Persona banner | `components/AppShell.tsx` | Full-width strip in `--glass-subtle` under the header, replacing `bg-secondary/60`. |
| Page header | `components/PageLayout.tsx` | Title in Space Grotesk 34px. Facts such as revision, quantity and mandatory count become pills: white 60%, `--glass-edge` border. |
| Section tabs | `index.css` (`.section-nav`, `.section-link`) | Segmented control instead of underline tabs: `--glass-subtle` track, 14px radius, 4px padding. Active tab `--glass-raised` 90% with `--shadow-pill`. |
| Panels | `index.css` (`.surface`), `panelClass` | `--glass-panel`, 22px radius, `--glass-edge`, `--shadow-panel`, top sheen. |
| Data tables | `components/DataTable.tsx` | Wrapper uses `.surface`. Header row `--glass-subtle`, uppercase 12px. Dividers `--border`. Row hover white 45%. Row headers 600. |
| Status chips | `index.css` (`.status-badge`) | 999px radius, 12px 600, 3 × 10px padding, a soft fill with strong text per status (next table). |
| Buttons | `components/ui/button.tsx` | Default: `--shadow-primary` plus sheen; `lg` becomes 46px tall with 14px radius. Outline: white 60% with `--glass-edge`. Ghost hover: white 45%. Secondary: teal 8%. |
| Inputs | `components/ui/input.tsx`, `textarea.tsx`, `selectClass` | White 60%, 1px border rgba(23,89,74,.25), 10px radius. Focus ring unchanged. |
| Menus | `index.css` (`.menu-content`) | `--glass-raised` 90%, 16px blur, `--shadow-panel`. Highlighted item teal 8%. |

### Decision package

`ProjectDecision.tsx` follows the mockup most closely.

- **Recommendation card:** a `--glass-panel` card at the top of Quotes. It shows an eyebrow (12px uppercase teal, “Decision package · recommended”), a 24px Space Grotesk title and a one-line reason. The **Approve vendor** button sits on the right. Approval adds a contract link below the recommendation.
- **Offers table:** the leading row gets a rgba(29,107,88,.07) tint through `rowClassName`. Score and price are right aligned and tabular.
- **Evidence timeline:** each fact is a 14px-radius tile. Fill steps down by age: newest white 60%, next 40%, older 25%. Text stays opaque. Each tile shows a 12px meta line (date · topic · status), the fact at 14px 500, then the excerpt at 13px italic or a source link.

### Status chip mapping

| Offer status (`eligibilityLabels`) | Chip |
| --- | --- |
| Eligible to finalize | success |
| Awaiting mandatory evidence | warning |
| Review newer reply | info |
| Mandatory deviation | destructive |
| Earlier offer, Older spec revision | neutral: muted text on `--glass-subtle` |

The header shows the current persona’s unread inbox count. The contract page lists the approved terms alongside the Markdown and PDF history.

## Accessibility and fallbacks

Every screen must stay readable with all transparency turned off, so each effect has a solid fallback.

- **Contrast:** body and muted text need at least 4.5:1, and chip text on its soft fill also needs 4.5:1. Check this against the worst case: `--glass-panel` over the mint circle at its most saturated. Focus rings and input borders need 3:1.
- **Reduce transparency:** under `@media (prefers-reduced-transparency: reduce)`, glass levels become solid (panel #ffffff, subtle #f1f6f4, raised #ffffff), blur is removed and the backdrop is hidden. Not every browser supports this query yet, so it is an extra, not the only fallback.
- **More contrast:** under `@media (prefers-contrast: more)`, use the reduced-transparency values and draw borders in `--input` #81958c.
- **Forced colours:** under `@media (forced-colors: active)`, panels keep a 1px `CanvasText` border, because the white glass edge disappears.
- **No backdrop-filter:** inside `@supports not (backdrop-filter: blur(1px))`, raise every glass fill to at least 85% white.
- **Performance:** keep blurred surfaces to the header, panels and open menus, at most about five on screen. Never blur table rows, list items or anything repeated per record.
- **Focus:** keep the current 2px `--ring` outline with 2px offset on links, buttons and tabs.
- **Print:** a solid white page with no backdrop or shadows.

## Implementation plan

The work is ten steps on one branch, in this order, because steps 1–4 restyle most screens before any page-level edits. Paths are under `frontend/`.

- [ ] **Tokens:** in `src/index.css`, update the `:root` colours, add the `--info`, `--glass-*`, `--radius-panel`, `--radius-tile` and `--shadow-*` tokens, and map them in `@theme inline`.
- [ ] **Fonts:** load Inter and Space Grotesk in `index.html` (it loads no fonts today) and set `--font-sans` and a new `--font-display` in `@theme`.
- [ ] **Backdrop:** add the fixed, `aria-hidden` backdrop element in `src/components/AppShell.tsx`.
- [ ] **Shared classes:** restyle `.surface`, `.status-badge` (with a `data-tone` attribute for success, warning, info, destructive, neutral), `.section-nav`, `.section-link`, `.menu-content` and `.menu-item`, and add `glass-subtle` and `glass-raised` utilities.
- [ ] **App shell:** header, nav pills, persona select and persona banner in `AppShell.tsx`.
- [ ] **Controls:** button variants in `src/components/ui/button.tsx`, then `input.tsx`, `textarea.tsx` and `selectClass` in `ProjectControls.tsx`.
- [ ] **Tables and chips:** header row and hover in `DataTable.tsx`; status chips wherever `eligibilityLabels` renders (`ProjectDecision.tsx`, `ProjectOffers.tsx`).
- [ ] **Decision package:** recommendation card, leading-row tint and evidence timeline tiles in `ProjectDecision.tsx`.
- [ ] **Fallbacks:** the reduced-transparency, more-contrast, forced-colours, no-backdrop-filter and print rules from the section above.
- [ ] **Check:** run `npm run build`, then open Projects, Vendors, Approvals and an item's Quotes tab. Repeat with Chrome DevTools rendering emulation for reduced transparency and forced colours.

`.surface` and `panelClass` are used across most feature pages, so step 4 changes them all at once. Review those pages after it before moving on.

## Open questions

- **Approvals count:** the mockup shows a pending count on the Approvals nav pill. Does the API already return a per-persona pending count, or does it need a new field?
- **Font hosting:** Google Fonts or self-hosted files? Self-hosting keeps the Docker demo working offline and sends no requests to Google.
- **Nested section tabs:** should nested `SectionLinks` also become segmented controls, or stay as underline tabs under a segmented parent?
- **PDF preview:** `SpecDocumentPreview.tsx` should probably keep the rendered PDF on solid white. Confirm the panel around it can still be glass.
- **Dark mode:** out of scope for this pass unless wanted. The glass levels would need a dark set.
