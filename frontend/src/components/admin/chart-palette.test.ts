/** The usage charts' colours come from the theme tokens, with the token values as fallback. */
import { FALLBACK_CHART_PALETTES, readChartPalette } from "@/components/admin/chart-palette";

afterEach(() => {
  const root = document.documentElement;
  root.classList.remove("dark");
  root.style.removeProperty("--color-accent-text");
  root.style.removeProperty("--color-type-method");
});

describe("readChartPalette", () => {
  it("reads the tokens of the current theme from <html>", () => {
    const root = document.documentElement;
    root.style.setProperty("--color-accent-text", "#123456");
    root.style.setProperty("--color-type-method", "#abcdef");
    const palette = readChartPalette("light", root);
    expect(palette.accent).toBe("#123456");
    expect(palette.series[0]).toBe("#abcdef");
    // Unset tokens (no stylesheet in jsdom) fall back to the light values.
    expect(palette.ink2).toBe(FALLBACK_CHART_PALETTES.light.ink2);
  });

  it("uses the dark values while the dark class is on and a token cannot be read", () => {
    document.documentElement.classList.add("dark");
    const palette = readChartPalette("dark");
    expect(palette.accent).toBe(FALLBACK_CHART_PALETTES.dark.accent);
    expect(palette.series).toHaveLength(7);
  });

  it("never mixes themes: a class that lags the resolved theme gives that theme's values", () => {
    document.documentElement.style.setProperty("--color-accent-text", "#123456");
    expect(readChartPalette("dark").accent).toBe(FALLBACK_CHART_PALETTES.dark.accent);
  });
});
