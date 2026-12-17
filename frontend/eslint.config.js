import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist", "coverage", "src/api/schema.d.ts"] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["src/**/*.{ts,tsx}"],
    languageOptions: { globals: globals.browser },
    plugins: { "react-hooks": reactHooks },
    rules: {
      ...reactHooks.configs.recommended.rules,
      // Money is an exact decimal STRING end to end: never turn it into a float by accident.
      "no-restricted-globals": ["error", { name: "parseFloat", message: "Costs stay exact strings." }],
      "no-restricted-properties": [
        "error",
        { object: "Number", property: "parseFloat", message: "Costs stay exact strings." },
      ],
    },
  },
  {
    // Classic browser scripts served as-is (no bundling), e.g. the pre-paint theme initializer.
    files: ["public/**/*.js"],
    languageOptions: { sourceType: "script", globals: globals.browser },
  },
  {
    files: ["vite.config.ts", "vite.proxy.ts", "tests/**/*.ts", "scripts/**/*.mjs"],
    languageOptions: { globals: globals.node },
  },
);
