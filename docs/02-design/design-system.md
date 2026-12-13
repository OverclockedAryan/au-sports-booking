# Design System & Visual Guidelines (Ahmedabad University Brand)

> **Sources of truth:** the official **AU brand guidelines PDF** (colours, logo) and the **v2 Penpot wireframes** ([wireframes.md](./wireframes.md)). Brand asset, font and icon choices are recorded in [ADR-010](../05-decisions/ADR-010-brand-assets-fonts-icons.md). Logo files live in [`assets/brand/`](./assets/brand/README.md).

## 1. Visual Philosophy
- **Calm and institutional:** warm off-white canvas, white cards, thin warm-grey lines, and AU Red used sparingly for the header, the one primary button on each screen, and the current selection.
- **Words first:** every state is written as a word ("3 left", "Full", "You're in"). Colour and icons support the word; they never replace it.
- **Big and simple:** large tap targets and readable text for students on phones between lectures and for reception staff at the sports desk.

## 2. Colour Tokens

### 2.1 Brand colours (from the AU brand guidelines)
| Token | Hex | Use |
| :--- | :--- | :--- |
| `au-red` | `#801214` | Primary. App header background, primary buttons, selected sport chip, active nav item, selected slot border. White text on AU Red is 10.4:1. |
| `au-charcoal` | `#434747` | Logo wordmark colour; strong secondary text and dark icons (9.4:1 on white). |
| `au-gold` | `#AE9562` | Accent only: "View only" role tag, small highlights. **Never use gold for text on white** (2.9:1); put ink text on gold instead (5.6:1). |
| `au-grey` | `#939598` | Decorative only (illustration strokes, separators). Not for text (3.0:1 on white). |
| `au-offwhite` | `#F2EFEC` | Light brand surface; secondary text on the AU-red header (9.1:1). |

> The earlier draft used `#9E1B32` ("AU Crimson") and generic Tailwind greys. Those values were wrong and must not be used.

### 2.2 Neutrals
| Token | Hex | Use |
| :--- | :--- | :--- |
| `ink` | `#1E2222` | Body text and headings (16.1:1 on white). |
| `slate` | `#5F6566` | Secondary text, captions, timestamps (5.9:1 on white, 5.5:1 on canvas). Also the border colour for form inputs, so field edges meet the 3:1 non-text contrast rule. |
| `canvas` | `#F7F5F2` | Page background. |
| `surface` | `#FFFFFF` | Cards, sheets, dialogs, tables. |
| `line` | `#E4E0DB` | Dividers, card outlines, table rules. |
| `line-strong` | `#CCC6BF` | Stronger dividers, empty dots in the spots meter, segmented-control track edges. Not for input borders. |
| `red-tint` | `#F8ECEC` | Selected slot and selected row background; active nav background. |
| `gold-tint` | `#F6F1E7` | Hint cards ("New here?") and the rules box. |

### 2.3 Status colours (always with an icon and a word)
| Status | Text / icon | Tint (fill) | Line (border) | Typical use |
| :--- | :--- | :--- | :--- | :--- |
| Success (green) | `#166534` | `#EEF9F1` | `#93D3A8` | Open slots, "Approved", "Approve ID" button (white on green 7.1:1) |
| Warning (amber) | `#8A5300` | `#FFF5DC` | `#EDC872` | Last spot, expiring-soon notices ("Ends in 12 days") |
| Danger | `#B42318` | `#FEF1F0` | — | Errors, destructive buttons (white on danger 6.6:1), "Rejected" |
| Info (blue) | `#1D4ED8` | `#EEF3FF` | — | "You're in" (your own booking), information banners, focus ring |
| Booked / full | — | `#E9E6E2` | — | Full slots (slate text 4.8:1, ink text 12.9:1) |
| Blocked / closed | — | `#EEF0F2` | `#9AA1A8` **dashed** | Admin blocks ("Closed · Practice") |

Contrast ratios above were checked against WCAG 2.2 AA (4.5:1 for normal text, 3:1 for large text and UI parts).

## 3. Typography
| Role | Font | Weight | Size / line height | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Page title, greeting | **Playfair Display** (stand-in for Zarah) | 700 (500 for greetings) | 28/34 mobile, 32/40 desktop | Page titles and greetings only ("Book a court", "Good morning, Aarav"). Never for buttons, tables, numbers or body text. |
| Section heading | Source Sans 3 | 700 | 18/24 | |
| Body | **Source Sans 3** (stand-in for Bliss 2) | 400 | 16/24 | Minimum 15 px for dense staff tables. |
| Labels, buttons, tabs | Source Sans 3 | 600 | 16/20 | Buttons start with a verb. |
| Emphasis, numbers | Source Sans 3 | 700 | as context | Stat tiles, "1 left". |
| Caption | Source Sans 3 | 400 | 14/20 | Secondary metadata only; never the only place important information appears. |

- **Times and counts** use `font-variant-numeric: tabular-nums` so columns line up. Times are written 12-hour with AM/PM ("2:10 PM"), in IST.
- **Brand fonts:** AU's brand fonts are **Zarah** (headlines) and **Bliss 2** (secondary). The brand guidelines PDF has no embedded fonts (all text is converted to outlines), so the fonts **cannot be extracted** from it. Both are commercial fonts and need **AU web licences** before they can be used on the site. Until then we use the free stand-ins above (open question in [Open Items](../06-open-items.md)).
- **Self-hosted:** fonts are installed from npm with `@fontsource/playfair-display` (weights 500, 700) and `@fontsource/source-sans-3` (weights 400, 600, 700) and bundled by Vite. **No Google Fonts CDN** — it would send every visitor's IP address to Google and would need extra domains in our Content Security Policy. Fontsource files use `font-display: swap`, so text shows immediately in the fallback font.
- **Swapping in the licensed fonts later** means changing only the two `--font-*` tokens in §9 and the font files.

## 4. Icons
- **Library:** [Lucide](https://lucide.dev) via `lucide-react` (tree-shaken; only imported icons are bundled). Stroke width 2 px, 20 px in buttons and lists, 24 px in navigation.
- **Always labelled:** every icon sits next to a visible text label. No icon-only buttons, except the close (`x`) button in sheets and dialogs, which still has an `aria-label`. Icons next to a label are `aria-hidden="true"`.
- **Colour:** icons take the colour of their text.

| Meaning | Lucide name | Meaning | Lucide name |
| :--- | :--- | :--- | :--- |
| Book | `calendar-plus` | Undo / cancel | `undo-2` |
| My bookings | `calendar-check` | Invite friends | `share-2` |
| Profile | `circle-user` | Whole court | `land-plot` |
| Home | `house` | Super admin | `shield-check` |
| Today | `calendar-clock` | Reception admin | `user-check` |
| ID checks | `id-card` | View only | `eye` |
| Block courts | `ban` | Booking rules | `sliders-horizontal` |
| Players | `users` | History & export | `history` |
| No-show | `user-x` | Activity log | `list-checks` |
| Warning | `triangle-alert` | Programmes | `graduation-cap` |
| Success | `circle-check` | Time | `clock` |
| Court | `map-pin` | Photo | `camera` |

Other icons used: `lock` (limit reached), `ellipsis` (More), `circle-help` (Help & how-to), `log-out` (Sign out), `download` (export), `info` (information banner), `x` (close).

## 5. Logo & Header
- **Files:** official vector logos extracted from the AU brand guidelines PDF (pages 4–7) — see [`assets/brand/README.md`](./assets/brand/README.md).
- **Header:** AU-red bar with the **white** horizontal logo on the left, the app name ("Sports Booking") in off-white, and the user's avatar on the right. Staff headers also show their role tag; View only users always see the gold "View only" tag.
- **Minimum size on web:** horizontal logo **125 px wide**; vertical logo **75 px wide**. Below that, use the vertical lock-up or the mark only (`au-mark`) for very small spaces such as the favicon.
- **Colours:** full-colour logo (mark `#801214`, wordmark `#434747`) on white or off-white; the official white version on AU Red. Nothing else.
- **Don't:** add shadows or outlines, place it on photos or patterns, stretch or squash it, rotate it, recolour it (other than the official white reversal), rebuild it from text, or crowd it with buttons. Leave clear space around it as the AU guidelines show.

## 6. Slot States

### 6.1 Student slot button (`<SlotButton>`, see [components.md](./components.md))
Driven by the slots API `state` field. Each state has a word; most also have an icon or the dot meter.

| State | API `state` | Text shown | Icon / graphic | Look | Can tap? |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Open | `open` | Time + "N left" (e.g. "3 left") | Dot meter: one dot per spot, filled = taken | Green tint, green line, green text | Yes |
| Last spot | `last` | "1 left", bold | Dot meter, one empty dot | Amber tint, amber line, amber text | Yes. Shown **only when exactly one spot is really free** — never as fake urgency (India's 2023 dark-pattern guidelines). |
| Full | `full` | "Full" | Dot meter, all filled | Booked/full fill `#E9E6E2`, slate text | No |
| You're in | `mine` | "You're in" | `circle-check` | Blue tint, blue border, blue text | Yes — opens your booking (Invite friends, Cancel) |
| Closed | `blocked` | "Closed" + block reason ("Practice") | `ban` | Blocked fill `#EEF0F2`, dashed `#9AA1A8` border, slate text | No |
| Limit reached | `limit` | "Limit reached" | `lock` | Canvas fill, line border, slate text | No — the quota line above the grid says why ("You've used your 2 bookings today") |
| Over | `past` | "Over" | — | Muted (canvas, slate text); folded away under "Show earlier times" | No |
| Selected | client-side | "Selected" | — | 2 px AU-red border, red-tint fill, AU-red text | Confirm sheet/dialog is open |

- **Whole-court venues** (`capacity = 1`) show **"Available"** (`land-plot` icon, green) instead of "1 left", and **"Booked"** instead of "Full". No dot meter.
- Students only ever see **counts** ("2 of 4 booked", "You + 2 others"), never other students' names.
- Non-tappable states are real disabled buttons (`aria-disabled`) so screen readers still announce them, e.g. "Court 2, 4 PM, Full".

### 6.2 Staff "Today" board cell
| Cell | Shows | Look |
| :--- | :--- | :--- |
| Has players | "3/4" + a segmented bar (one segment per spot, filled = booked) | White surface, charcoal filled segments, `line` empty segments |
| Full | "4/4" + full bar + "Full" | Booked/full fill |
| Empty | "0/4" | White surface, empty bar |
| Whole court | "Booked" (with the player's name) or "Free" | As above |
| Blocked | `ban` + reason ("Practice") | Blocked fill, dashed border |
| Current hour | Column header labelled **"Now"** | AU-red header marker |
| Past hours | Counts in slate | Muted |
| Selected | Roster panel open for this cell | 2 px AU-red border |

A no-show frees the spot, so the count drops (e.g. "3/4" → "2/4") and the roster shows "1 spot free".

## 7. Spacing, Radius & Elevation
- **Spacing:** 4 px base (Tailwind's default `--spacing: 0.25rem`). Common steps: 4, 8, 12, 16, 24, 32, 48. Mobile screen padding 16 px; card padding 16 px; desktop page padding 32 px.
- **Radius:** 6 px inputs and small buttons, 8 px slot buttons and buttons, 12 px cards and panels, 16 px top corners of bottom sheets and dialogs, fully round for chips, pills and tags.
- **Elevation:** flat by default (cards use a `line` border, not a shadow). Shadows only for things that float above the page: bottom sheets, dialogs, toasts and the sticky save bar (`0 8px 24px rgb(0 0 0 / 0.10)`). Sheets and dialogs dim the page with ink at ~40% opacity.

## 8. Accessibility Rules
- **Target:** WCAG 2.2 AA.
- **Tap targets:** at least **44 × 44 px** (48 px for primary actions on mobile, e.g. Approve / Reject, slot buttons, bottom tabs). At least 8 px between neighbouring targets; on mobile, Approve and Reject are kept apart.
- **Text size:** body text **16 px** (minimum 15 px in dense staff tables); nothing below 14 px. Layout must survive 200% zoom and text-only zoom.
- **Colour is never the only signal:** every state has a word, plus an icon or meter. Errors say what went wrong and how to fix it.
- **Contrast:** 4.5:1 for normal text, 3:1 for large text, icons and input borders (see §2).
- **Every icon has a visible text label** (see §4).
- **Keyboard (desktop):** everything reachable with Tab, in a logical order; visible focus ring (3 px `#1D4ED8` outline with 2 px offset; white on the AU-red header). Sheets and dialogs trap focus, close with Esc and return focus to what opened them. ID checks also support **A** (approve), **R** (reject) and **→** (next student).
- **Screen readers:** semantic HTML first (`button`, `nav`, `table`, headings in order). Grid refreshes and toasts are announced through a polite live region; errors through an assertive one.
- **Time limits:** undo toasts are not the only way to undo — the same action stays available in the roster row or in My bookings while it is still allowed.
- **Motion:** keep animation short; respect `prefers-reduced-motion`.

## 9. Tailwind CSS v4 Tokens
All brand values live in one `@theme` block (`frontend/src/index.css`). Tailwind generates utilities from it, e.g. `bg-au-red`, `text-ink`, `border-line`, `bg-success-tint`, `font-heading`, `rounded-lg`, `shadow-sheet`.

```ts
// frontend/src/main.tsx — self-hosted fonts (no Google Fonts CDN)
import "@fontsource/playfair-display/500.css";
import "@fontsource/playfair-display/700.css";
import "@fontsource/source-sans-3/400.css";
import "@fontsource/source-sans-3/600.css";
import "@fontsource/source-sans-3/700.css";
```

```css
/* frontend/src/index.css */
@import "tailwindcss";

@theme {
  /* Fonts — stand-ins until AU licenses Zarah and Bliss 2 */
  --font-heading: "Playfair Display", Georgia, "Times New Roman", serif;
  --font-sans: "Source Sans 3", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;

  /* AU brand */
  --color-au-red: #801214;
  --color-au-charcoal: #434747;
  --color-au-gold: #AE9562;
  --color-au-grey: #939598;
  --color-au-offwhite: #F2EFEC;

  /* Neutrals */
  --color-ink: #1E2222;
  --color-slate: #5F6566;
  --color-canvas: #F7F5F2;
  --color-surface: #FFFFFF;
  --color-line: #E4E0DB;
  --color-line-strong: #CCC6BF;
  --color-red-tint: #F8ECEC;
  --color-gold-tint: #F6F1E7;

  /* Status — always paired with an icon and a word */
  --color-success: #166534;
  --color-success-tint: #EEF9F1;
  --color-success-line: #93D3A8;
  --color-warning: #8A5300;
  --color-warning-tint: #FFF5DC;
  --color-warning-line: #EDC872;
  --color-danger: #B42318;
  --color-danger-tint: #FEF1F0;
  --color-info: #1D4ED8;
  --color-info-tint: #EEF3FF;

  /* Slot fills */
  --color-slot-full: #E9E6E2;
  --color-slot-blocked: #EEF0F2;
  --color-slot-blocked-line: #9AA1A8;

  /* Radius */
  --radius-sm: 6px;
  --radius-md: 8px;
  --radius-lg: 12px;
  --radius-xl: 16px;

  /* Elevation */
  --shadow-sheet: 0 8px 24px rgb(0 0 0 / 0.10);
}
```

Hover and pressed states for AU-red buttons are derived from the token (for example `color-mix(in oklab, var(--color-au-red) 85%, black)`), not new brand colours.

## 10. Responsive Layout
- **Mobile (< 768 px):** single column; bottom tabs; sport chips scroll sideways; court cards with a 3-column time grid; sheets slide up from the bottom; staff tables scroll sideways with a sticky first column.
- **Desktop (>= 768 px):** students get a top bar and a courts × times board (courts as columns, times as rows) with a right rail; staff get a left sidebar and a courts × hours board (courts as rows, hours as columns, current hour labelled "Now") with a roster side panel. Dialogs replace bottom sheets.
