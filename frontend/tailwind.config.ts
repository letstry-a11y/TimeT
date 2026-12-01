import type { Config } from "tailwindcss";

const config: Config = {
  content: [
    "./src/pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/components/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/app/**/*.{js,ts,jsx,tsx,mdx}",
  ],
  theme: {
    extend: {
      colors: {
        surface: "var(--paper)",
        primary: {
          100: "var(--mint)", 300: "var(--gridline)", 500: "var(--green)",
          600: "var(--accent-button)", 700: "var(--accent-button-hover)",
        },
      },
      backgroundColor: {
        gray: { 50: "var(--highlight)", 100: "var(--subtle)", 200: "var(--selected)" },
        blue: { 100: "var(--blue-paper)" }, green: { 50: "var(--highlight)", 100: "var(--mint)" },
        orange: { 100: "var(--warm-paper)" }, yellow: { 100: "var(--warm-paper)" },
        red: { 50: "var(--rose-paper)", 100: "var(--rose-paper)" }, purple: { 100: "var(--violet-paper)" },
      },
      textColor: {
        gray: {
          300: "var(--muted)", 400: "var(--muted)", 500: "var(--muted)",
          600: "var(--soft-ink)", 700: "var(--soft-ink)", 900: "var(--ink)",
        },
        primary: { 600: "var(--green)", 700: "var(--green-strong)" },
        blue: { 600: "var(--blue-ink)", 700: "var(--blue-ink)" },
        green: { 600: "var(--green)", 700: "var(--green)", 800: "var(--green-strong)" },
        purple: { 600: "var(--violet-ink)" }, orange: { 600: "var(--amber)", 700: "var(--amber)" },
        red: { 500: "var(--caution)", 600: "var(--caution)", 700: "var(--caution)" },
        amber: { 700: "var(--amber)" }, yellow: { 700: "var(--amber)" },
      },
      borderColor: {
        DEFAULT: "var(--border)",
        gray: { 100: "var(--border)", 200: "var(--border)", 300: "var(--gridline)" },
        green: { 200: "var(--gridline)" },
      },
    },
  },
  plugins: [],
};
export default config;
