import { useEffect, useRef, useState } from "react";
import { api, type Health, isValidKey, setWorkspaceKey } from "./api";
import { Settings } from "./components/Settings";
import { useRoute } from "./hooks";
import { Dashboard } from "./views/Dashboard";
import { DocumentView } from "./views/DocumentView";
import { HowItWorks } from "./views/HowItWorks";

export default function App() {
  const route = useRoute();
  const [health, setHealth] = useState<Health | null>(null);
  const [offline, setOffline] = useState(false);
  const [settings, setSettings] = useState(false);
  const main = useRef<HTMLElement>(null);
  const page = route.name === "doc" ? route.id : route.name;
  const shown = useRef(page);

  useEffect(() => {
    let timer: number | undefined;
    const check = () =>
      api.health().then(
        (value) => {
          setHealth(value);
          setOffline(false);
        },
        () => {
          setOffline(true);
          timer = window.setTimeout(check, 20000); // the page wakes up by itself when the API does
        },
      );
    check();
    return () => window.clearTimeout(timer);
  }, []);

  useEffect(() => {
    if (route.name !== "doc") document.title = route.name === "how" ? "How it works · Parchi" : "Parchi · serverless document pipeline";
    if (shown.current === page) return;
    shown.current = page;
    main.current?.focus({ preventScroll: true }); // keyboard and screen reader users land in the new page
  }, [page, route.name]);

  useEffect(() => {
    if (route.name === "join") {
      if (isValidKey(route.key)) setWorkspaceKey(route.key);
      window.location.replace(`${window.location.pathname}#/`);
      window.location.reload();
    }
  }, [route]);

  return (
    <>
      <header className="topbar">
        <div className="topbar-inner">
          <a className="brand" href="#/">
            <span className="brand-mark">
              parchi<span>.</span>
            </span>
            <span className="brand-sub">serverless document pipeline</span>
          </a>
          <nav className="nav">
            <a href="#/" aria-current={route.name === "home" || route.name === "doc" ? "page" : undefined}>
              Ledger
            </a>
            <a href="#/how" aria-current={route.name === "how" ? "page" : undefined}>
              How it works
            </a>
            <button onClick={() => setSettings(true)}>Settings</button>
            <span className={`env${offline ? " down" : ""}`} title="API status">
              <b aria-hidden="true">●</b>{" "}
              {offline ? "API offline" : health ? `${health.stage} · ${health.region} · ${health.engine}` : "connecting"}
            </span>
          </nav>
        </div>
      </header>
      <main className="shell" ref={main} tabIndex={-1}>
        {route.name === "doc" ? (
          <DocumentView key={route.id} id={route.id} engine={health?.engine} />
        ) : route.name === "how" ? (
          <HowItWorks engine={health?.engine} />
        ) : (
          <Dashboard health={health} offline={offline} />
        )}
      </main>
      <footer>
        Parchi · UCS531 Cloud Computing project, Thapar Institute of Engineering &amp; Technology · Hardik Pajiala,
        Shikhar Goel, Rumnik Dhillon ·{" "}
        <a href="https://github.com/pajiala99/parchi" target="_blank" rel="noreferrer">
          source on GitHub
        </a>
      </footer>
      {settings && <Settings health={health} onClose={() => setSettings(false)} />}
    </>
  );
}
