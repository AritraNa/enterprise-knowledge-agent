// From Uiverse.io by andrew-demchenk0 - https://uiverse.io/andrew-demchenk0/odd-squid-52
// MIT License, Copyright (c) andrew-demchenk0 (A)

"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const links = [
  ["Knowledge Agent", "/ui/policies-ask.html"],
  ["Compliance Agent", "/ui/compliance.html"],
  ["Compare policies", "/ui/policies-compare.html"],
  ["Drafting", "/ui/documents-create.html"],
] as const;

export function AppSidebar({ showLogo = true }: { showLogo?: boolean }) {
  const pathname = usePathname();
  if (pathname === "/ui/login.html") return null;

  return <header className="topbar">
    <Link className="brand" href="/ui/policies-ask.html">
      {showLogo && <span className="brand-mark" aria-hidden="true" />}
      Enterprise Knowledge Agent
    </Link>
    <nav className="nav" aria-label="Primary navigation" data-server-sidebar="true">
      {links.map(([label, href]) => {
        const active = pathname === href;
        return <Link key={href} className={active ? "active" : ""} href={href} aria-current={active ? "page" : undefined}>{label}</Link>;
      })}
      <details className="nav-group">
        <summary>Ingest Docs</summary>
        <div>
          <Link href="/ui/policies-upload.html">Knowledge documents</Link>
          <Link href="/ui/employees-upload.html">Employee Data</Link>
        </div>
      </details>
    </nav>
    <div id="sidebar-account" className="sidebar-account">
      <Link className="uiverse-settings-button" href="/ui/settings.html" aria-current={pathname === "/ui/settings.html" ? "page" : undefined}>
        <svg xmlns="http://www.w3.org/2000/svg" width="20" viewBox="0 0 20 20" height="20" fill="none" className="uiverse-settings-icon" aria-hidden="true">
          <g strokeWidth="1.5" strokeLinecap="round" stroke="#5d41de">
            <circle r="2.5" cy="10" cx="10" />
            <path fillRule="evenodd" clipRule="evenodd" d="m8.39079 2.80235c.53842-1.51424 2.67991-1.51424 3.21831-.00001.3392.95358 1.4284 1.40477 2.3425.97027 1.4514-.68995 2.9657.82427 2.2758 2.27575-.4345.91407.0166 2.00334.9702 2.34248 1.5143.53842 1.5143 2.67996 0 3.21836-.9536.3391-1.4047 1.4284-.9702 2.3425.6899 1.4514-.8244 2.9656-2.2758 2.2757-.9141-.4345-2.0033.0167-2.3425.9703-.5384 1.5142-2.67989 1.5142-3.21831 0-.33914-.9536-1.4284-1.4048-2.34247-.9703-1.45148.6899-2.96571-.8243-2.27575-2.2757.43449-.9141-.01669-2.0034-.97028-2.3425-1.51422-.5384-1.51422-2.67994.00001-3.21836.95358-.33914 1.40476-1.42841.97027-2.34248-.68996-1.45148.82427-2.9657 2.27575-2.27575.91407.4345 2.00333-.01669 2.34247-.97026z" />
          </g>
        </svg>
        <span className="uiverse-settings-label">Settings</span>
      </Link>
    </div>
  </header>;
}
