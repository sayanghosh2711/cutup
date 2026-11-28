import type { Config } from "tailwindcss";

/**
 * Design tokens.
 *   slate / panel / raised / line  - the edit-bay surfaces, darkest to lightest
 *   paper / mute                   - text
 *   cue                            - caption-highlight yellow: primary actions and "active" state
 *   hot / cool                     - the two ends of the virality score ramp
 */
const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}", "./lib/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        slate: "#171A22",
        panel: "#1F232E",
        raised: "#2A2F3D",
        line: "#3A4051",
        paper: "#F1EEE6",
        mute: "#9BA1B0",
        cue: "#FFD93D",
        hot: "#FF5A76",
        cool: "#6FD3C4",
      },
      fontFamily: {
        display: ["var(--font-display)", "ui-sans-serif", "system-ui", "sans-serif"],
        sans: ["var(--font-body)", "ui-sans-serif", "system-ui", "sans-serif"],
      },
    },
  },
  plugins: [],
};

export default config;
