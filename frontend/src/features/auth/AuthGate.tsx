import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, SIGNED_OUT_EVENT } from "../../api/client";
import type { AuthStatus } from "../../api/types";

const AuthContext = createContext<{ status: AuthStatus; signOut: () => void } | null>(null);

/** Who is signed in, and how to sign out -- null where signing in isn't set up. */
function useAuth() {
  return useContext(AuthContext);
}

/**
 * On a server with signing in (backend core/auth.py) shows the sign-in page
 * until there is a session, and again when the server says it ended (any
 * 401). Where signing in isn't set up (a personal computer) the app opens
 * directly.
 */
export function AuthGate({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  const check = useCallback(() => {
    api.authStatus().then(
      (s) => {
        setStatus(s);
        setError(null);
      },
      (err: Error) => setError(`Cannot reach the server: ${err.message}`),
    );
  }, []);

  useEffect(() => {
    check();
    const onSignedOut = () => setStatus((s) => (s?.enabled ? SIGNED_OUT : s));
    window.addEventListener(SIGNED_OUT_EVENT, onSignedOut);
    return () => window.removeEventListener(SIGNED_OUT_EVENT, onSignedOut);
  }, [check]);

  if (error) {
    return (
      <div className="login">
        <div className="login__card">
          <div className="error">{error}</div>
          <button className="btn" onClick={check}>
            Try again
          </button>
        </div>
      </div>
    );
  }
  if (!status) return null;
  if (status.enabled && !status.user) return <LoginPage onSignedIn={setStatus} />;

  const signOut = () => {
    void api.logout().finally(() => setStatus(SIGNED_OUT));
  };
  if (status.enabled && status.must_change_password) {
    return <NewPasswordPage user={status.user ?? ""} onChanged={setStatus} onSignOut={signOut} />;
  }
  return <AuthContext.Provider value={status.enabled ? { status, signOut } : null}>{children}</AuthContext.Provider>;
}

const SIGNED_OUT: AuthStatus = { enabled: true, user: null, role: null, must_change_password: false };
const MIN_PASSWORD = 10; // backend core/auth.py MIN_PASSWORD

/** After signing in with a temporary password (backend: must_change): set a
 * new one before anything else -- the server refuses every other call. */
function NewPasswordPage({
  user,
  onChanged,
  onSignOut,
}: {
  user: string;
  onChanged: (s: AuthStatus) => void;
  onSignOut: () => void;
}) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const problem =
    next && next.length < MIN_PASSWORD
      ? `At least ${MIN_PASSWORD} characters.`
      : repeat && next !== repeat
        ? "The two new passwords differ."
        : null;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onChanged(await api.changePassword(current, next));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login">
      <form className="login__card" onSubmit={submit}>
        <h1 className="login__title">Set a new password</h1>
        <p className="muted login__subtitle">
          Signed in as {user} with a temporary password. Choose your own to continue.
        </p>
        <input type="text" autoComplete="username" value={user} readOnly hidden />
        <label className="login__field">
          <span>Temporary password</span>
          <input
            type="password"
            autoComplete="current-password"
            value={current}
            onChange={(e) => setCurrent(e.target.value)}
            autoFocus
          />
        </label>
        <label className="login__field">
          <span>New password ({MIN_PASSWORD}+ characters)</span>
          <input type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
        </label>
        <label className="login__field">
          <span>New password again</span>
          <input
            type="password"
            autoComplete="new-password"
            value={repeat}
            onChange={(e) => setRepeat(e.target.value)}
          />
        </label>
        {(problem || error) && <div className="error">{problem ?? error}</div>}
        <button className="btn" type="submit" disabled={busy || !current || !next || next !== repeat || !!problem}>
          {busy ? "Saving…" : "Save and continue"}
        </button>
        <button className="btn btn--ghost" type="button" onClick={onSignOut}>
          Sign out
        </button>
      </form>
    </div>
  );
}

function LoginPage({ onSignedIn }: { onSignedIn: (s: AuthStatus) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onSignedIn(await api.login(username, password));
    } catch (err) {
      setError((err as Error).message);
      setPassword("");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login">
      <form className="login__card" onSubmit={submit}>
        <h1 className="login__title">Ecosim — Results Explorer</h1>
        <p className="muted login__subtitle">Sign in to continue.</p>
        <label className="login__field">
          <span>User name</span>
          <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} autoFocus />
        </label>
        <label className="login__field">
          <span>Password</span>
          <input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {error && <div className="error">{error}</div>}
        <button className="btn" type="submit" disabled={busy || !username || !password}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}

/** Whether this user may change what the app runs on for everyone (the
 * shared data sources, reference-area packs): yes without signing in, else
 * administrators only. Everyone adds and removes data of their own. */
export function useCanManage(): boolean {
  const auth = useAuth();
  return !auth || auth.status.role === "admin";
}

/** "admin · Sign out" next to the theme switch, where signing in is on. */
export function SignOutButton() {
  const auth = useAuth();
  if (!auth) return null;
  return (
    <button
      className="btn btn--ghost"
      onClick={auth.signOut}
      title={`Signed in as ${auth.status.user} (${auth.status.role})`}
    >
      {auth.status.user} · Sign out
    </button>
  );
}
