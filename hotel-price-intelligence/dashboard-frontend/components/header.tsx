"use client";
// Top navigation bar of the dashboard apps
import Link from "next/link";
import { usePathname } from "next/navigation";
import { Building2, ChartNoAxesCombined, CircleAlert, Compass, FlaskConical, Info } from "lucide-react";
import { daysSince, longDate } from "@/lib/format";
import { L, stalenessBanner } from "@/lib/labels";
import { useSnapshot } from "./snapshot-provider";

export function Header({ audience }: { audience: "hotelier" | "customer" }) {
  const pathname = usePathname();
  const snapshot = useSnapshot();
  const link = (href: string, label: string, icon: React.ReactNode) => <Link href={href} aria-current={pathname === href ? "page" : undefined}>{icon}{label}</Link>;
  const isHotelier = audience === "hotelier";
  const AudienceIcon = isHotelier ? Building2 : Compass;
  const asOf = snapshot.status === "ready" ? snapshot.data.snapshot.dataAsOf : null;
  const baseline = snapshot.status === "ready" && snapshot.data.snapshot.predictionSource === "persistence_baseline";
  return <header className="site-header">
    <div className="header-inner">
      <Link href="/" className="brand" aria-label="RateScope — trang chủ">
        <span className="brand-icon"><ChartNoAxesCombined size={23} aria-hidden="true" /></span>
        <span>{L.brand}<span className="brand-sub">{L.brandSub}</span></span>
      </Link>
      <nav aria-label="Điều hướng chính" className="role-nav">
        {link("/", isHotelier ? L.navHotelier : L.navConsumer, <AudienceIcon size={16} aria-hidden="true" />)}
        {link("/model", L.navModel, <Info size={16} aria-hidden="true" />)}
      </nav>
      <span className="header-date">Dữ liệu tới <strong>{asOf ? longDate(asOf) : "—"}</strong></span>
    </div>
    <div className={`sample-banner ${snapshot.status === "error" ? "banner-error" : ""}`} role="status">
      {snapshot.status === "error" ? <><CircleAlert size={14} aria-hidden="true" /><span>{snapshot.error.message}</span><button type="button" className="link-button" onClick={snapshot.reload}>{L.retry}</button></>
        : asOf ? <><FlaskConical size={14} aria-hidden="true" /><span>{stalenessBanner(asOf, daysSince(asOf), baseline)}</span></>
        : <span>{L.loading}</span>}
    </div>
  </header>;
}
