import { useEffect, useState } from "react";

import { AdminUsersPanel } from "./AdminUsersPanel";
import { DrpPanel } from "./DrpPanel";
import { ModelStackPanel } from "./ModelStackPanel";
import "./adminShell.css";

type AdminSection = "users" | "drp" | "model-stack";

const ADMIN_SECTIONS: { id: AdminSection; label: string; icon: React.ReactNode }[] = [
  {
    id: "users",
    label: "Users",
    icon: (
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
        <circle cx="9" cy="8" r="3.2" />
        <path d="M3 19c0-3.3 2.7-5.5 6-5.5s6 2.2 6 5.5" />
      </svg>
    ),
  },
  {
    id: "drp",
    label: "DRP",
    icon: (
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
        <path d="M12 3l8 3v6c0 4.5-3.5 7.7-8 9-4.5-1.3-8-4.5-8-9V6z" />
      </svg>
    ),
  },
  {
    id: "model-stack",
    label: "Model Stack",
    icon: (
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
        <rect x="4" y="4" width="16" height="5" rx="1.5" />
        <rect x="4" y="12" width="16" height="5" rx="1.5" />
        <path d="M8 17v3m8-3v3" />
      </svg>
    ),
  },
];

function sectionFromHash(): AdminSection {
  const raw = window.location.hash.replace(/^#\/?/, "").split("?")[0] ?? "";
  const second = raw.split("/")[1] ?? "";
  return ADMIN_SECTIONS.some((item) => item.id === second) ? (second as AdminSection) : "users";
}

function normalizeAdminHash(): void {
  const hash = window.location.hash || "";
  const base = hash.split("?")[0];
  const first = base.replace(/^#\/?/, "").split("/")[0] ?? "";
  if (first !== "admin") return;
  const section = sectionFromHash();
  if (base !== `#/admin/${section}`) {
    const query = hash.includes("?") ? hash.slice(hash.indexOf("?")) : "";
    window.history.replaceState(
      null,
      "",
      window.location.pathname + window.location.search + `#/admin/${section}` + query,
    );
  }
}

export function AdminShell() {
  const [, setHashTick] = useState(0);
  const section = sectionFromHash();

  useEffect(() => {
    const sync = () => {
      normalizeAdminHash();
      setHashTick((t) => t + 1);
    };
    sync();
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);

  return (
    <div className="app-admin-mount">
      <nav className="adm-subnav" aria-label="Admin sections">
        {ADMIN_SECTIONS.map((item) => {
          const active = section === item.id;
          return (
            <a
              key={item.id}
              href={`#/admin/${item.id}`}
              className={`adm-pill${active ? " active" : ""}`}
              aria-current={active ? "page" : undefined}
            >
              {item.icon}
              <span>{item.label}</span>
            </a>
          );
        })}
      </nav>
      <div className="adm-body">
        {section === "users" && <AdminUsersPanel />}
        {section === "drp" && (
          <div className="adm-drp-host">
            <DrpPanel mode="advanced" />
          </div>
        )}
        {section === "model-stack" && <ModelStackPanel />}
      </div>
    </div>
  );
}
