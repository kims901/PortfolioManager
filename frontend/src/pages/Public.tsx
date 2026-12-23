import { SignIn, SignUp } from "@clerk/react";
import { Link } from "react-router-dom";
import agentFlow from "../assets/agent-flow.svg";
import dashboardPreview from "../assets/dashboard-preview.svg";
import heroPattern from "../assets/hero-pattern.svg";
import { Brand, Icon } from "../components/Icons";
import { SimulatedBanner } from "../components/Layout";

const FEATURES = [
  {
    icon: Icon.search,
    title: "Researched decisions",
    text: "Before each run the trader gets a short, dated research brief with sources, built from fresh web searches and its own notes.",
  },
  {
    icon: Icon.note,
    title: "A rationale for every trade",
    text: "Every buy and sell comes with a written reason, and each run ends with a short appraisal you can read later.",
  },
  {
    icon: Icon.trend,
    title: "A strategy that learns",
    text: "The trader reviews how its past trades actually performed and updates its own strategy, with every version kept.",
  },
  {
    icon: Icon.clock,
    title: "Runs on your schedule",
    text: "Turn on a schedule, from every 15 minutes to once a day, or press Run now whenever you like.",
  },
  {
    icon: Icon.pie,
    title: "A clear portfolio view",
    text: "Value over time, allocation, a holdings heatmap and profit on every position, refreshed while you watch.",
  },
  {
    icon: Icon.shield,
    title: "Paper trading only",
    text: "It starts with $10,000 of simulated money. It never connects to a broker and never places a real order.",
  },
];

function PublicTop() {
  return (
    <header className="public-top">
      <Link className="brand-block" to="/" aria-label="Portfolio Manager home">
        <Brand />
      </Link>
      <div className="row">
        <Link className="btn btn-ghost" to="/login">
          Sign in
        </Link>
        <Link className="btn btn-primary" to="/signup">
          Get started
        </Link>
      </div>
    </header>
  );
}

export function Landing() {
  return (
    <div className="public">
      <SimulatedBanner />
      <PublicTop />
      <main className="landing" id="main">
        <section className="hero" aria-labelledby="hero-title">
          <div className="hero-copy">
            <span className="pill eyebrow" data-tone="accent">
              {Icon.bolt(14)} AI portfolio management, simulated
            </span>
            <h1 id="hero-title">
              Your own AI trader that <em>learns from every trade</em>
            </h1>
            <p className="lead">
              It researches the market, manages a <strong>simulated</strong> $10,000 portfolio and explains every
              decision. Then it studies its own results and sharpens its strategy over time.
            </p>
            <div className="row">
              <Link className="btn btn-primary btn-lg" to="/signup">
                Create an account
              </Link>
              <Link className="btn btn-lg" to="/login">
                Sign in
              </Link>
            </div>
            <div className="hero-proof">
              <div>
                <strong>$10,000</strong>
                <span>simulated starting cash</span>
              </div>
              <div>
                <strong>4</strong>
                <span>starting styles</span>
              </div>
              <div>
                <strong>0</strong>
                <span>real orders, ever</span>
              </div>
            </div>
          </div>
          <div className="hero-visual">
            <img src={dashboardPreview} alt="The Portfolio Manager dashboard with portfolio value, allocation and recent trades (sample data)" />
          </div>
        </section>

        <section aria-labelledby="features-title" className="row" style={{ flexDirection: "column", alignItems: "stretch", gap: 28 }}>
          <div className="section-head">
            <h2 id="features-title">Everything you need to watch an AI manage money</h2>
            <p>One trader, one portfolio, and a clear record of what it did and why.</p>
          </div>
          <ul className="features">
            {FEATURES.map((f) => (
              <li className="card feature" key={f.title}>
                <span className="feature-icon">{f.icon(20)}</span>
                <h3>{f.title}</h3>
                <p>{f.text}</p>
              </li>
            ))}
          </ul>
        </section>

        <section className="showcase" aria-labelledby="how-title">
          <img src={agentFlow} alt="One run: a planner picks a focus, a researcher gathers sources, and a trader decides" />
          <div className="row" style={{ flexDirection: "column", alignItems: "stretch", gap: 22 }}>
            <div className="section-head">
              <h2 id="how-title">How a run works</h2>
              <p>Each step gets only the information it needs, so decisions stay focused and easy to follow.</p>
            </div>
            <ol className="steps">
              <li>
                <div>
                  <strong>Plan</strong>
                  <p>Checks market hours and limits, then picks today's research focus from your strategy and holdings.</p>
                </div>
              </li>
              <li>
                <div>
                  <strong>Research</strong>
                  <p>Searches the web and its notes, and returns a short brief with sources and dates.</p>
                </div>
              </li>
              <li>
                <div>
                  <strong>Trade or hold</strong>
                  <p>Buys, sells or waits, writes a reason for each trade, and updates its strategy when results call for it.</p>
                </div>
              </li>
            </ol>
          </div>
        </section>

        <section className="cta-band" aria-label="Get started">
          <div>
            <h2>Start with $10,000 of simulated money</h2>
            <p>Pick a starting style and watch your trader work. You can reset it any time.</p>
          </div>
          <Link className="btn btn-primary btn-lg" to="/signup">
            Create an account
          </Link>
        </section>
      </main>
      <footer className="public-foot">
        <p className="disclaimer">
          Paper trading only. The app never connects to a broker or places real orders. Nothing here is financial advice.
        </p>
      </footer>
    </div>
  );
}

function AuthAside() {
  return (
    <aside className="auth-aside" aria-label="About Portfolio Manager">
      <img className="hero-art" src={heroPattern} alt="" />
      <Link className="brand-block" to="/" aria-label="Portfolio Manager home">
        <Brand />
      </Link>
      <div>
        <h2>Your portfolio, managed by an AI trader</h2>
        <p>Research, trades and a strategy that improves with every result. All with simulated money.</p>
      </div>
      <div className="auth-preview">
        <img src={dashboardPreview} alt="Portfolio Manager dashboard preview (sample data)" />
      </div>
      <ul className="auth-points">
        <li>{Icon.check(16)} A written rationale for every trade</li>
        <li>{Icon.check(16)} Value, allocation and profit on every position</li>
        <li>{Icon.check(16)} Paper trading only, never a real order</li>
      </ul>
    </aside>
  );
}

export function Login() {
  return (
    <div className="auth-split">
      <AuthAside />
      <main className="auth-main" id="main">
        <h1>Welcome back</h1>
        <SignIn routing="path" path="/login" signUpUrl="/signup" fallbackRedirectUrl="/home" />
        <p className="disclaimer">Simulated trading. Not financial advice.</p>
      </main>
    </div>
  );
}

export function Signup() {
  return (
    <div className="auth-split">
      <AuthAside />
      <main className="auth-main" id="main">
        <h1>Create your account</h1>
        <SignUp routing="path" path="/signup" signInUrl="/login" fallbackRedirectUrl="/home" />
        <p className="disclaimer">Simulated trading. Not financial advice.</p>
      </main>
    </div>
  );
}
