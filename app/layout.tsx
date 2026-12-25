import type { Metadata } from "next";
import { connection } from "next/server";
import type { ReactNode } from "react";
import { AppSidebar } from "./app-sidebar";
import { localDemoMode } from "./runtime-config";

export async function generateMetadata(): Promise<Metadata> {
  await connection();
  return {
    title: "Enterprise Knowledge Agent",
    description: "Search organization knowledge and get answers grounded in source documents.",
    icons: localDemoMode() ? null : { icon: "/ui/favicon.png" },
  };
}

export default async function RootLayout({ children }: Readonly<{ children: ReactNode }>) {
  await connection();
  return <html lang="en"><head>
    <link rel="stylesheet" href="/app-assets/styles.css" />
  </head><body><AppSidebar showLogo={!localDemoMode()} />{children}</body></html>;
}
