import type { Config } from "tailwindcss";

const config: Config = {
  darkMode: "class",
  content: [
    "./src/pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/components/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/app/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      colors: {
        tattva: {
          bg: "var(--tattva-bg)",
          surface: "var(--tattva-surface)",
          surfaceAlt: "var(--tattva-surface-alt)",
          border: "var(--tattva-border)",
          text: "var(--tattva-text)",
          muted: "var(--tattva-muted)",
          accent: "var(--tattva-accent)",
          accentFg: "var(--tattva-accent-fg)",
        },
      },
      fontFamily: {
        sans: ["Inter", "system-ui", "-apple-system", "Segoe UI", "Roboto", "sans-serif"],
        mono: ["JetBrains Mono", "ui-monospace", "SFMono-Regular", "monospace"],
      },
    },
  },
  plugins: [],
};

export default config;
