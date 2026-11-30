/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        brand: {
          50: "#eef4ff",
          100: "#dbe7ff",
          500: "#3566f2",
          600: "#2750d6",
          700: "#1f3fb0",
        },
      },
    },
  },
  plugins: [],
};
