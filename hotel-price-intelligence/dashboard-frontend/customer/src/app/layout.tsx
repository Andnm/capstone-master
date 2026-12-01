// Root layout of the customer app
import type { Metadata } from "next";
import { DashboardShell, sharedMetadata } from "@/components/dashboard-shell";
import "react-day-picker/style.css";
import "@/styles/globals.css";

export const metadata: Metadata = {
  ...sharedMetadata,
  title: { default: "Khách đặt phòng · RateScope", template: "%s · RateScope" },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="vi">
      <body><DashboardShell audience="customer">{children}</DashboardShell></body>
    </html>
  );
}
