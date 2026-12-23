// Site footer shown on every page: ownership credit and the simulated-trading notice.

import { Link } from "react-router-dom";

export const OWNER_NAME = "Kamran Ahmad";

export function SiteFooter({ compact = false }: { compact?: boolean }) {
  const year = new Date().getFullYear();
  return (
    <footer className={`site-footer${compact ? " site-footer-compact" : ""}`}>
      <div className="site-footer-inner">
        <p className="site-footer-owner">
          © {year} Portfolio Manager. Designed, built and owned by <strong>{OWNER_NAME}</strong>.
        </p>
        {!compact && (
          <nav className="site-footer-links" aria-label="Footer">
            <Link to="/">Home</Link>
            <Link to="/login">Sign in</Link>
            <Link to="/signup">Create an account</Link>
          </nav>
        )}
        <p className="site-footer-note">
          Paper trading with simulated money. Not financial advice. No real orders are ever placed.
        </p>
      </div>
    </footer>
  );
}
