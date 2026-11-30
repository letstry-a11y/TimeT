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
          100: "#20404e", 300: "#5c9ba5", 500: "#51afbd",
          600: "#246573", 700: "#2c7481",
        },
      },
      backgroundColor: {
        gray: { 50: "#192c3c", 100: "#233748", 200: "#30485a" },
        blue: { 100: "#223f5c" }, green: { 50: "#173432", 100: "#204139" },
        orange: { 100: "#493425" }, yellow: { 100: "#443b27" },
        red: { 50: "#392a32", 100: "#472e37" }, purple: { 100: "#353047" },
      },
      textColor: {
        gray: {
          300: "#879baa", 400: "#9fb1c1", 500: "var(--muted)",
          600: "#b5c6d3", 700: "#ccdae4", 900: "var(--ink)",
        },
        primary: { 600: "var(--green)", 700: "#a4edf1" },
        blue: { 600: "#91c7fc", 700: "#b1d8ff" },
        green: { 600: "#86d9b2", 700: "#a4e8c7", 800: "#bcf0d6" },
        purple: { 600: "#cfb9f3" }, orange: { 600: "#f1b885", 700: "#f6c79e" },
        red: { 500: "#ffaba9", 600: "#ffb4ae", 700: "#ffc5bc" },
        amber: { 700: "var(--amber)" }, yellow: { 700: "var(--amber)" },
      },
      borderColor: {
        DEFAULT: "var(--border)",
        gray: { 100: "var(--border)", 200: "#405466", 300: "#5c7183" },
        green: { 200: "#376457" },
      },
    },
  },
  plugins: [],
};
export default config;
