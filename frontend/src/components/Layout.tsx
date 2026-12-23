import { UserButton } from "@clerk/react";
import { NavLink, Outlet } from "react-router-dom";
import { usePortfolio } from "../hooks";
import { toggleTheme } from "../theme";
import { SiteFooter } from "./Footer";
import { Brand, Icon } from "./Icons";

export function SimulatedBanner() {
  return (
    <div className="sim-banner" role="note">
      {Icon.info(15)}
      Simulated paper trading with fake money. Nothing here is financial advice, and no real orders are placed.
    </div>
  );
}

function ThemeToggle() {
  return (
    <button className="theme-toggle" onClick={() => toggleTheme()} aria-label="Switch between light and dark theme">
      <svg className="theme-icon icon-moon" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" />
      </svg>
      <svg className="theme-icon icon-sun" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <circle cx="12" cy="12" r="4" />
        <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
      </svg>
    </button>
  );
}

function MarketBadge() {
  const { data } = usePortfolio();
  const source = data?.market.source;
  return (
    <div className="market" aria-live="polite">
      <span className="label">Market data</span>
      <div className="market-badge" data-source={source}>
        <span className="market-dot" aria-hidden="true" />
        <span>{source === "massive" ? "Live market" : source === "simulator" ? "Simulated prices" : "Connecting"}</span>
      </div>
      <span className="market-status">
        {data ? (data.market.is_market_open ? "Market open" : "Market closed") : ""}
      </span>
    </div>
  );
}

export function Layout() {
  return (
    <>
      <SimulatedBanner />
      <div className="shell">
        <aside className="sidebar">
          <NavLink className="brand-block" to="/home" aria-label="Portfolio Manager, dashboard">
            <Brand />
          </NavLink>
          <nav className="nav" aria-label="Main">
            <NavLink to="/home">
              {Icon.dashboard()}
              Dashboard
            </NavLink>
            <NavLink to="/strategy">
              {Icon.strategy()}
              Strategy
            </NavLink>
            <NavLink to="/schedule">
              {Icon.schedule()}
              Schedule
            </NavLink>
            <NavLink to="/settings">
              {Icon.settings()}
              Settings
            </NavLink>
          </nav>
          <MarketBadge />
          <div className="sidebar-spacer" />
          <p className="disclaimer disclaimer-side">Paper trading only. Not financial advice.</p>
          <div className="sidebar-foot">
            <ThemeToggle />
            <UserButton />
          </div>
        </aside>
        <main className="main" id="main">
          <Outlet />
          <SiteFooter compact />
        </main>
      </div>
    </>
  );
}
