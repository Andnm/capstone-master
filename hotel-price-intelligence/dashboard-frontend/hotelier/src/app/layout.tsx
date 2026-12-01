// Root layout of the hotelier app
import type { Metadata } from "next";
import { DashboardShell, sharedMetadata } from "@/components/dashboard-shell";
import "@/styles/globals.css";

export const metadata: Metadata = {
  ...sharedMetadata,
  title: { default: "Chủ khách sạn · RateScope", template: "%s · RateScope" },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="vi">
      <body><DashboardShell audience="hotelier">{children}</DashboardShell></body>
    </html>
  );
}
