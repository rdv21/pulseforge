# Visual quality & consistency — scout findings

Scope: design-token adoption, cross-surface (web vs QML) consistency, contrast,
theme handling, scaling, data-viz readability, strip alignment. Read-only; no
runtime (reasoned from CSS/JS/QML source).

### PF-visual-1 — Light theme leaves the accent tokens pastel, so accent text fails WCAG AA
- **severity**: high
- **concern**: visual
- **location**: pulseforge/web/css/tokens.css:34
- **evidence**: The light block only restates surfaces/text: `html[data-theme="light"]{ --bg:#E9ECF2; --win:#F6F8FB; ... --tx:#1B2028; --txd:#4E5765; --txf:#7B8492; ...}` (tokens.css:34-39) — `--ac`/`--acd` are NOT overridden, so they stay `--ac:#9CD4F7; --acd:#3DAEE9` (tokens.css:5). Accent is used as text in many places, e.g. `.rv{font-size:10px;color:var(--ac)...}` (app.css:107), `.fgrid .v{...color:var(--ac)}` (app.css:265), `.hint b{color:var(--ac)}` (app.css:154), `.mtab.on{color:var(--ac)}` (app.css:280). `#9CD4F7` on `#E9ECF2` ≈ **1.35:1**.
- **why**: Clicking Light makes every accent-coloured label/value effectively invisible; this is a user-reachable accessibility regression (AA needs 4.5:1 for text).
- **fix**: Add `--ac`/`--acd` (and the per-accent ramps) for `html[data-theme="light"]`, or introduce a dedicated `--ac-text` token that is dark-enough on light surfaces and route accent *text* through it.
- **gate_risk**: medium (only repaints in light theme; goldens are dark)
- **needs_runtime**: no
- **status**: open

### PF-visual-2 — `--txf` secondary text is below AA everywhere it is used
- **severity**: high
- **concern**: visual
- **location**: pulseforge/web/css/tokens.css:4
- **evidence**: `--tx:#D3DAE3; --txd:#8C94A3; --txf:#5f6774;` and `--txf` is the colour of most small labels: `.ps{font-size:10px;color:var(--txf)}` (app.css:102), `.sec{font-size:10px;...color:var(--txf)}` (app.css:103), `.pk{...font-size:8px;color:var(--txf)}` (app.css:130), `.sll{font-size:10px;color:var(--txf)}` (app.css:139). Measured contrast: `#5f6774` on `--bg #0B0D11` = **3.41:1**, on `--s1 #161a22` = **3.05:1**, on `--s3 #232a35` = **2.53:1**.
- **why**: Informational text (section headers, units, hints, app lists) sits well under 4.5:1 at 8–10px; it reads as decoration and fails users with low vision.
- **fix**: Raise `--txf` toward ~`#8A93A3` (≈4.5:1 on `--bg`) and set a 10px floor on the 8–9px labels.
- **gate_risk**: medium (repaints tuned goldens)
- **needs_runtime**: no
- **status**: open

### PF-visual-3 — QML desktop UI is a second, dark-only visual language that diverges from the web tokens
- **severity**: high
- **concern**: visual
- **location**: pulseforge/qml/Main.qml:22
- **evidence**: Web tokens: `--bg:#0B0D11 ... --ac:#9CD4F7; --acd:#3DAEE9; --tx:#D3DAE3` (tokens.css:2-5). QML: `readonly property color bgDark: "#0d0d14" ... accent: "#4a9eff" ... textColor: "#c8c8d0"` (Main.qml:22-31), duplicated verbatim in MicSettingsWindow.qml:33-40, SoundboardWindow.qml:18-28, ChannelStrip.qml:38-46, Fader.qml:19-23. There is no light/theme variable anywhere in `pulseforge/qml` (grep for `data-theme`/light hits only the web files).
- **why**: The desktop mixer and the web panel look like two different products (different accent hue `#4a9eff` vs `#9CD4F7`, different surfaces), and a user who selected Light still gets a dark desktop UI.
- **fix**: Extract one shared palette module (or generated QML singleton) seeded from the tokens.css values and consume it in every QML file; at minimum align `accent`→`#3DAEE9`/`#9CD4F7`, `bgDark`→`#0B0D11`, `bgCard`→`#12161d`/`#161a22`.
- **gate_risk**: low (QML is outside the pixel gate)
- **needs_runtime**: no
- **status**: open

### PF-visual-4 — EQ spectrum colour is a hardcoded green matching no token, and the "hot" zone hardcodes the default accent
- **severity**: medium
- **concern**: visual
- **location**: pulseforge/web/css/app.css:291
- **evidence**: `.eqspec{fill:rgba(90,204,106,.18);stroke:rgba(90,204,106,.5);...}` and `.eqspec.voice{fill:rgba(90,204,106,.30);stroke:rgba(90,204,106,.85);...}` (app.css:292) use rgb(90,204,106), which matches neither `--green:#6FD68A` = rgb(111,214,138) (tokens.css:6) nor the QML spectrum green `spectrumColor:"#3a8a4a"` (ParametricEQ.qml:16). `.eqzone.hot{fill:rgba(156,212,247,.09)}` (app.css:287) hardcodes the default cyan `--ac` (rgb 156,212,247).
- **why**: The EQ display is the primary data-viz on the mic surface; its colours drift from the palette and the "hot" band never re-tints when the user changes accent, breaking accent/theme consistency.
- **fix**: Use `color-mix(in srgb,var(--green) 18%,transparent)` etc. for `.eqspec`/`.eqspec.voice`, and `color-mix(in srgb,var(--ac) 9%,transparent)` for `.eqzone.hot`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-visual-5 — eq-display.js writes the same green inline, duplicating a CSS rule that was never shipped
- **severity**: medium
- **concern**: visual
- **location**: pulseforge/web/js/mic/eq-display.js:224
- **evidence**: `specPath.setAttribute("style", "fill:rgba(90,204,106,.30);stroke:rgba(90,204,106,.85)")`, with the comment "Inline bridge for the QML's brighter 'voice' green until the foundation ships `.eqspec.voice` in css/app.css (requested in the report)." The `.eqspec.voice` rule *does* exist (app.css:292) but with different rgba and the inline style wins over it.
- **why**: The voice-state colour now lives in two places (js + css) with two different literals; the inline style also overrides any future token-based fix.
- **fix**: Delete the inline `setAttribute("style", …)` branch and keep only the class toggle; rely on the `.eqspec.voice` rule using `var(--green)`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-visual-6 — VU meter colours diverge from the web palette and even from the QML window background
- **severity**: medium
- **concern**: visual
- **location**: pulseforge/qml/components/VUMeter.qml:18
- **evidence**: `tintGreen:"#4caf50"; tintYellow:"#d4a824"; tintRed:"#e04040"` (VUMeter.qml:18-20), `readonly property color bg:"#0e0e16"` (22) and border `ctx.strokeStyle = "#22222e"` (123). Web meter: `.vf` ends in `var(--amber)`/`var(--red)` (app.css:66) with `--green:#6FD68A; --amber:#E3B261; --red:#FF6B7A` (tokens.css:6) and `.vbar{...background:rgba(0,0,0,.5)}` (app.css:64). `#0e0e16` also differs from the QML window bg `#0d0d14` (Main.qml:22).
- **why**: The meters are the app's most-watched data-viz; different greens/yellows/reds across surfaces make level reading inconsistent, and the meter well doesn't match the strip surface.
- **fix**: Default the tints to the shared palette (`#6FD68A`/`#E3B261`/`#FF6B7A`) and `bg` to the window-bg token.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-visual-7 — Channel strips re-tint the meter to a third green/yellow pair
- **severity**: medium
- **concern**: visual
- **location**: pulseforge/qml/components/ChannelStrip.qml:199
- **evidence**: Per-instance overrides `tintGreen: "#3a9a5a"; tintYellow: "#aabd3a"` (ChannelStrip.qml:199-200) differ from the VUMeter defaults (`#4caf50`/`#d4a824`), so the channel meters and the master meter (which does not override, ChannelStrip.qml:239-247) render the same level in different colours.
- **why**: Two meters side by side in one window use different greens for identical data, which reads as a bug.
- **fix**: Remove the per-instance tint overrides and let VUMeter use the single shared palette.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-visual-8 — QML waveform/trim colours differ from the web clip editor for the same tool
- **severity**: medium
- **concern**: visual
- **location**: pulseforge/qml/SoundboardWindow.qml:1350
- **evidence**: QML trim handles `ctx.strokeStyle = "#ff8c42"` (SoundboardWindow.qml:1350, 1359) and clip bars `"#2a6a4a"/"#3a8a4a"` (1329-1332). Web clip editor uses `--amber:#E3B261` for trim (`#popClip .trimh{...background:var(--amber)...}` app.css:1046,1098) and `--green` for kept audio (`.rmwave i{background:var(--green)}` app.css:894; `.bars i.keep{background:var(--green)}` app.css:1043).
- **why**: The same clip editor reads as a different tool per surface (orange vs amber trim; two different greens for kept audio), and `#ff8c42` is not in either palette.
- **fix**: Use the shared palette (`#E3B261` trim, `#6FD68A` kept, `--txf` discarded) in the QML canvas `onPaint`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-visual-9 — QML "stream green" and dim-text constants are inconsistent across files
- **severity**: medium
- **concern**: visual
- **location**: pulseforge/qml/components/ChannelStrip.qml:45
- **evidence**: `streamGreen:"#2a8a4a"` (ChannelStrip.qml:45) vs `streamGreen:"#3a8a4a"` in Main.qml:31 and SoundboardWindow.qml:25. Inactive toggle text is literal `"#888"` (ChannelStrip.qml:130,158) while `textDim:"#7a7a88"` (ChannelStrip.qml:43).
- **why**: The stream green shifts between the mixer, main window and soundboard, and `#888` matches no token, so "inactive" text varies arbitrarily.
- **fix**: Define one stream-green and one dim-text constant (shared palette) and consume it in all QML files.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-visual-10 — Light theme leaves several filled controls white-on-white (no light override)
- **severity**: medium
- **concern**: visual
- **location**: pulseforge/web/css/app.css:30
- **evidence**: `.dev{...background:rgba(255,255,255,.045);border:1px solid var(--line)}` (app.css:30), `.tbtn2{...background:rgba(255,255,255,.045)}` (35), `.tbtn{...background:rgba(255,255,255,.05)}` (79), `.pill{...background:rgba(255,255,255,.05)}` (109) have **no** `html[data-theme="light"]` counterpart, whereas `.row`/`.block`/`.arow`/`.rack`/`.scard` all do (app.css:105,150,159,229,371). On `--win:#F6F8FB` a 4.5% white fill is imperceptible.
- **why**: In light theme the device chips, titlebar buttons, strip STR/MUTE toggles and category pills lose their fill and read as unbounded text, so controls no longer look clickable.
- **fix**: Add the mirror rule, e.g. `html[data-theme="light"] .dev,html[data-theme="light"] .tbtn2,html[data-theme="light"] .tbtn,html[data-theme="light"] .pill{background:rgba(0,0,0,.04)}`.
- **gate_risk**: low (light-only)
- **needs_runtime**: no
- **status**: open

### PF-visual-11 — Literal RGB copies of token colours do not follow the chosen accent
- **severity**: medium
- **concern**: visual
- **location**: pulseforge/web/css/app.css:874
- **evidence**: `.kind{color:var(--ac);border-color:rgba(156,212,247,.35)}` (app.css:874; also 1010, 1124) uses literal rgb(156,212,247) — exactly the default cyan `--ac` (tokens.css:5). Same pattern for `.kind.user{border-color:rgba(177,140,247,.35)}` (875,1011,1125) = `--violet #B18CF7`. app.css contains 181 literal `rgba(...)` values, many being RGB copies of `--green`/`--amber`/`--red`/`--ac`/`--violet`.
- **why**: When the user selects emerald/violet/rose, these borders keep a cyan/violet edge, so accent switching is visually incomplete.
- **fix**: Replace accent copies with `color-mix(in srgb,var(--ac) 35%,transparent)` (and `var(--violet)` for the user chip); sweep the other literal token copies.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-visual-12 — `#popClip` re-declares the whole token set, a second source of truth
- **severity**: medium
- **concern**: visual
- **location**: pulseforge/web/css/app.css:998
- **evidence**: `#popClip{--bg:#0B0D11;--win:#12161d;--s1:#161a22;--s2:#1b2029;--s3:#232a35;--line:rgba(255,255,255,.07);...--ac:#9CD4F7;--acd:#3DAEE9;...}` (app.css:998-1001) duplicates `:root` from tokens.css and defines no light-theme variants.
- **why**: Every change to tokens.css (e.g. the accent fix in PF-visual-1) will silently bypass the clip editor; the two palettes will drift.
- **fix**: Delete the `#popClip` token block and inherit `:root`, or add the identical light-theme overrides there.
- **gate_risk**: medium (popClip resting pixels)
- **needs_runtime**: no
- **status**: open

### PF-visual-13 — Locked mixer geometry with `overflow:hidden` clips content on narrow windows
- **severity**: medium
- **concern**: visual
- **location**: pulseforge/web/css/tokens.css:19
- **evidence**: tokens.css:12-19 declares `--main-w:864px; --main-h:486px` and comments "locked main-window geometry — the mixer never stretches or squashes." `body{...height:100vh;overflow:hidden}` (app.css:43) and `#app{...align-items:center;padding:12px}` (app.css:13-14) provide no horizontal scroll or reflow.
- **why**: If the viewport/host window is narrower than ~864px + gutter, outer strips clip off-screen with no scrollbar and no responsive fallback, so channels become unreachable.
- **fix**: Allow scroll/shrink (`#app{overflow:auto}`) or add a `@media (max-width:880px)` that reduces strip gaps / meter height so all strips stay reachable.
- **gate_risk**: medium
- **needs_runtime**: no
- **status**: open

### PF-visual-14 — QML layout is fully fixed-px with no UI scale, unlike the web panel
- **severity**: low
- **concern**: visual
- **location**: pulseforge/qml/Main.qml:34
- **evidence**: `stripWidth:195` (Main.qml:34), `minContentWidth = numStrips * stripWidth + (numStrips - 1) * stripSpacing` (39), `width: minWindowWidth` (42). The web panel exposes a user-facing scale control: `var SCALES = [100,125,150,175,200]` (settings.js:208) applied by the host. QML has no equivalent.
- **why**: Desktop users on HiDPI or who want a larger mixer have no size control, and the fixed 6×195 px row cannot adapt.
- **fix**: Add a scale factor (user setting or `Screen`/`devicePixelRatio`-aware) driving `stripWidth`, margins and `font.pixelSize`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-visual-15 — Stream meters omit the green→amber→red level convention
- **severity**: low
- **concern**: visual
- **location**: pulseforge/web/css/app.css:67
- **evidence**: `.vf{...background:linear-gradient(0deg,var(--green) 0%,var(--green) 55%,var(--amber) 78%,var(--red) 100%)}` (app.css:66) but `.vf.st{background:linear-gradient(0deg,var(--acd),var(--ac))}` (app.css:67) — the stream fill is a flat accent ramp with no amber/red threshold band, so overload is signalled only by the clip LED (`strips.js:46` adds `.clipLed` to every column).
- **why**: The two meters in a strip encode level with different colour conventions; a user watching the stream column loses the approaching-clip cue the main meter gives.
- **fix**: Give `.vf.st` an amber/red top segment (or add the same threshold overlay) so both meters share one green→amber→red reading.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open
