/** @type {import('tailwindcss').Config} */
module.exports = {
  content: ["../internal/httpui/templates/*.html"],
  safelist: [
    "status-running",
    "status-stopped",
    "status-absent",
    "status-unavailable",
    "status-busy",
  ],
  theme: {
    extend: {
      colors: {
        bg: "var(--color-bg)",
        surface: "var(--color-surface)",
        border: "var(--color-border)",
        text: "var(--color-text)",
        muted: "var(--color-muted)",
        accent: "var(--color-accent)",
        "on-accent": "var(--color-on-accent)",
        focus: "var(--color-focus)",
        success: "var(--color-success)",
        "success-bg": "var(--color-success-bg)",
        warning: "var(--color-warning)",
        "warning-bg": "var(--color-warning-bg)",
        danger: "var(--color-danger)",
        "danger-bg": "var(--color-danger-bg)",
        "danger-button": "var(--color-danger-button)",
        "on-danger": "var(--color-on-danger)",
      },
      fontFamily: {
        sans: ['"Segoe UI"', "system-ui", "-apple-system", "BlinkMacSystemFont", '"Helvetica Neue"', "Arial", "sans-serif"],
        mono: ['"SFMono-Regular"', "Consolas", '"Liberation Mono"', "Menlo", "monospace"],
      },
    },
  },
  plugins: [],
};
