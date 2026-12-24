// Light/dark theme. Dark is the default; a choice made with the toggle is saved and wins. The choice is a data-theme attribute on
// <html>; the CSS reacts through its :root[data-theme="..."] blocks.

const KEY = "portfolio-manager-theme";
export type Theme = "dark" | "light";

export function applyTheme(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
  window.dispatchEvent(new Event("themechange"));
}

export function savedTheme(): Theme {
  return (localStorage.getItem(KEY) as Theme | null) ?? "dark";
}

export function toggleTheme(): Theme {
  const next: Theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  applyTheme(next);
  localStorage.setItem(KEY, next);
  return next;
}
