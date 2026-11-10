// ESLint flat config for the PulseForge web control panel.
//
// The web panel is plain ES6 with no build step, so this config is
// deliberately dependency-light (no preset package) and correctness-focused:
// it catches real mistakes — duplicate keys, unreachable code, assignments in
// conditions — without flooding the report with style nits.
//
// `no-undef` and `no-unused-vars` are off in Wave 0 because the browser globals
// and cross-file exports are not declared anywhere; turning them on would
// produce hundreds of false positives. They are tracked as findings.

export default [
  {
    ignores: [
      "node_modules/**",
      "pulseforge/web/img/**",
      "_check_sqlite.js",
    ],
  },
  {
    files: ["pulseforge/web/**/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "module",
    },
    rules: {
      // Correctness rules only — all have zero pre-existing violations.
      "no-dupe-args": "error",
      "no-dupe-keys": "error",
      "no-dupe-else-if": "error",
      "no-unreachable": "error",
      "no-cond-assign": "error",
      "no-constant-condition": "error",
      "no-func-assign": "error",
      "no-invalid-regexp": "error",
      "no-obj-calls": "error",
      "no-sparse-arrays": "error",
      "no-unsafe-negation": "error",
      "no-unsafe-optional-chaining": "error",
      "use-isnan": "error",
      "valid-typeof": "error",
      "no-self-assign": "error",
      "no-self-compare": "error",
      "no-unmodified-loop-condition": "error",
    },
  },
];
