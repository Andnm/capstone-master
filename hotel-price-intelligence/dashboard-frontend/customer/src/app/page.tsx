import type { Metadata } from "next";
import { CustomerDashboard } from "../components/customer-dashboard";

export const metadata: Metadata = { title: "Khách đặt phòng" };
export default function CustomerPage() { return <CustomerDashboard />; }
