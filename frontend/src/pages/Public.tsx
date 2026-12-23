import { SignIn, SignUp } from "@clerk/react";
import { Link } from "react-router-dom";
import { SimulatedBanner } from "../components/Layout";

export function Landing() {
  return (
    <>
      <SimulatedBanner />
      <main className="landing" id="main">
        <h1>Portfolio Manager</h1>
        <p style={{ fontSize: 17 }}>
          Your own AI trader researches the market and manages a <strong>simulated</strong> $10,000 portfolio. It
          learns from how its trades actually perform and updates its strategy over time.
        </p>
        <ul className="muted">
          <li>Pick a starting style: Patience, Bold, Systematic or Crypto.</li>
          <li>Run it on a schedule or whenever you click Run now.</li>
          <li>See every trade with its written rationale, and how the strategy changes.</li>
        </ul>
        <p className="disclaimer">
          Paper trading only. The app never connects to a broker or places real orders. Nothing here is financial advice.
        </p>
        <div className="row">
          <Link className="btn btn-primary" to="/signup">
            Create an account
          </Link>
          <Link className="btn" to="/login">
            Sign in
          </Link>
        </div>
      </main>
    </>
  );
}

export function Login() {
  return (
    <main className="auth-page" id="main">
      <SignIn routing="path" path="/login" signUpUrl="/signup" fallbackRedirectUrl="/home" />
      <p className="disclaimer">Simulated trading. Not financial advice.</p>
    </main>
  );
}

export function Signup() {
  return (
    <main className="auth-page" id="main">
      <SignUp routing="path" path="/signup" signInUrl="/login" fallbackRedirectUrl="/home" />
      <p className="disclaimer">Simulated trading. Not financial advice.</p>
    </main>
  );
}
