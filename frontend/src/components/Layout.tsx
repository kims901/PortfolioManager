import { UserButton } from "@clerk/react";
import { NavLink, Outlet } from "react-router-dom";
import { usePortfolio } from "../hooks";
import { SiteFooter } from "./Footer";
import { Brand, Icon } from "./Icons";
import { ThemeToggle } from "./ThemeToggle";

export function SimulatedBanner() {
  return (
    <div className="sim-banner" role="note">
      {Icon.info(15)}
      Simulated paper trading with fake money. Nothing here is financial advice, and no real orders are placed.
    </div>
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
