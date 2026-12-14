// Page shell with header and snapshot context for both dashboard apps
import type { Metadata } from "next";
import { Header } from "@/components/header";
import { SnapshotProvider } from "@/components/snapshot-provider";
import { L } from "@/lib/labels";

export const sharedMetadata: Metadata = {
  description: "Bảng theo dõi giá niêm yết đã quan sát và mốc ngắn hạn để tham khảo, bản demo hồi cứu. Không phải trang đặt phòng.",
  robots: { index: false, follow: false },
};

export function DashboardShell({ children, audience }: Readonly<{ children: React.ReactNode; audience: "hotelier" | "customer" }>) {
  return (
    <SnapshotProvider>
      <a href="#main-content" className="skip-link">{L.skipLink}</a>
      <Header audience={audience} />
      <main id="main-content" className="page-container">{children}</main>
      <footer className="site-footer">
        <div className="footer-inner">
          <span className="footer-brand">{L.brand} <span>{L.footerBrandNote}</span></span>
          <p>{L.footerText}</p>
        </div>
      </footer>
    </SnapshotProvider>
  );
}
