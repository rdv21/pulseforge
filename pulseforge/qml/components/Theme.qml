pragma Singleton
import QtQuick

// ═════════════════════════════════════════════════════════════════════════════
// Theme — the single source of truth for the QML desktop UI palette.
//
// WHY (PF-visual-3,6,7,8,9,14): the QML mixer used to repeat the same literals
// across Main.qml, MicSettingsWindow.qml, SoundboardWindow.qml and every
// component, and its greens/accents/dims had drifted away from the web control
// panel. Values below are seeded from the web design tokens
// (pulseforge/web/css/tokens.css `:root`) so the two surfaces share one visual
// language. Update a value here and both the mixer and the web panel stay in
// step.
//
// NOTE: the QML surface is intentionally dark-only. The web panel additionally
// has `html[data-theme="light"]` overrides in tokens.css; those are NOT applied
// on the desktop, which always renders the dark tokens. If a light desktop
// theme is ever wanted, add it here (PF-visual-3).
// ═════════════════════════════════════════════════════════════════════════════
QtObject {
    id: theme

    // ─── Surfaces ─── (tokens: --bg/--win/--s1/--s2/--s3)
    readonly property color bg:        "#0B0D11"   // --bg   window backdrop (was #0d0d14)
    readonly property color win:       "#12161d"   // --win  app frame
    readonly property color card:      "#161a22"   // --s1   cards / strips (was #16161f)
    readonly property color cardHover: "#1b2029"   // --s2   hover cards (was #1c1c28)
    readonly property color raised:    "#232a35"   // --s3   raised surface / borders

    // QML-only inset surface (grooves, unselected toggles). No web token;
    // kept so filled controls read as controls (cf. PF-visual-10 on the web).
    readonly property color inset:     "#22222e"
    readonly property color insetHi:   "#33333f"
    readonly property color insetLine: "#272b34"   // ≈ --line flattened over --bg
    readonly property color line2:     "#383d48"   // ≈ --line2 flattened over --bg

    // ─── Text ─── (tokens: --tx/--txd; --txf raised toward AA, PF-visual-2)
    readonly property color text:      "#D3DAE3"   // --tx
    readonly property color textDim:   "#8C94A3"   // --txd  secondary labels
    readonly property color textFaint: "#5f6774"   // --txf  faint/hint text

    // ─── Accent ─── (tokens: --ac/--acd)
    readonly property color accent:     "#3DAEE9"  // --acd  fills/borders/active
    readonly property color accentText: "#9CD4F7"  // --ac   accent-coloured text
    readonly property color accentDim:  Qt.darker("#3DAEE9", 1.45)  // dark accent
    readonly property color accentDeep: "#2a5a8a"  // legacy deep accent (status bar)

    // ─── Signal colours ─── (tokens: --green/--amber/--red/--violet)
    readonly property color green: "#6FD68A"       // --green
    readonly property color amber: "#E3B261"       // --amber
    readonly property color red:   "#FF6B7A"       // --red
    readonly property color violet:"#B18CF7"       // --violet

    // Derived fills: solid surfaces that must carry white/near-white label text
    // cannot use the light `--green` directly, so a darker sibling is provided.
    readonly property color greenFill: Qt.darker("#6FD68A", 1.5)   // stream toggle on
    readonly property color redFill:   Qt.darker("#FF6B7A", 1.35)  // mute/record fill

    // Spectrum green used by the web EQ display (PF-visual-4). Idle vs "voice"
    // differ only by alpha in the paint code, matching the web `.eqspec`.
    readonly property color spectrum:  "#5ACC6A"
    readonly property color spectrumFill: "#5ACC6A"

    // Extra semantic aliases so call sites read clearly.
    readonly property color streamGreen: green
    readonly property color muteRed:     red
    readonly property color recordRed:   red
    readonly property color trim:        amber   // clip trim handles (web --amber, PF-visual-8)
    readonly property color gold:        "#d4a017"  // publish/assign accent

    // Error / destructive-action chrome (derived from --red and the gold accent).
    readonly property color dangerSurface: Qt.darker("#FF6B7A", 6)
    readonly property color dangerBorder:  Qt.darker("#FF6B7A", 3)
    readonly property color dangerText:    Qt.lighter("#FF6B7A", 1.2)
    readonly property color goldSurface:   Qt.darker("#d4a017", 6)

    readonly property color scrim: "#cc000000"   // modal backdrop (80% black)
    readonly property color accentSurface: "#0f1f2a"  // status-toast backdrop

    // ─── UI scale (PF-visual-14) ───
    // A single user/host-settable scale factor driving the fixed-px mixer
    // geometry. Defaults to 1.0, which reproduces the locked layout exactly.
    // The web panel exposes scales 100–200%; a host can set `Theme.scale`
    // from the same setting.
    property real scale: 1.0
    function sc(px) { return Math.round(px * scale) }
}
