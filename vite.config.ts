import { defineConfig } from "vite-plus";

export default defineConfig({
  fmt: {
    ignorePatterns: ["**/*.md", "dist/**", "src/fixtures/**"],
  },
  lint: {
    ignorePatterns: ["dist/**", "src/fixtures/**"],
    options: {
      typeAware: true,
      typeCheck: true,
    },
  },
  test: {
    include: ["src/**/*.test.ts"],
  },
  pack: {
    entry: ["src/cli.ts"],
    fixedExtension: false,
    target: "node22",
  },
});
