import type { Config } from "tailwindcss";

const config: Config = {
  content: [
    "./src/pages/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/components/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/app/**/*.{js,ts,jsx,tsx,mdx}",
    "./src/lib/**/*.{ts,tsx}",
  ],
  theme: {
    extend: {
      fontSize: {
        xs: ["0.8125rem", { lineHeight: "1.25rem" }],
        sm: ["0.9375rem", { lineHeight: "1.5rem" }],
      },
      colors: {
        // Mực tím: màu chính của giao diện.
        ink: {
          50: "#F4F1FD",
          100: "#ECE8FA",
          200: "#DAD2F5",
          300: "#C9BEF0",
          400: "#9D89DC",
          500: "#6F52C4",
          600: "#4B2E9E",
          700: "#3F2688",
          800: "#341F70",
          900: "#291858",
        },
        // Bút đỏ: chỉ dành cho phần thầy cô chấm.
        pen: "#B3132B",
        // Xám ngả tím để hợp với mực tím.
        slate: {
          50: "#F5F5FA",
          100: "#ECEBF3",
          200: "#DAD7E6",
          300: "#C2BED4",
          400: "#746F90",
          500: "#5A5573",
          600: "#4B4664",
          700: "#3A3554",
          800: "#2C2646",
          900: "#211A3D",
        },
      },
      fontFamily: {
        sans: ["var(--font-sans)", "Segoe UI", "Roboto", "Arial", "sans-serif"],
        // Chữ viết tay, chỉ dành cho điểm và lời phê của thầy cô.
        hand: ["var(--font-hand)", "cursive"],
        mono: [
          "JetBrains Mono",
          "ui-monospace",
          "SFMono-Regular",
          "Menlo",
          "Monaco",
          "Consolas",
          "monospace",
        ],
      },
    },
  },
  plugins: [],
};

export default config;
