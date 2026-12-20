import type { Metadata } from "next";
import LandingShowcase from "@/components/landing/LandingShowcase";

export const metadata: Metadata = {
  title: "AZARK OS — Local-first orchestration",
  description:
    "Explore AZARK OS: a local-first operator workspace with owner-controlled, fail-closed governance.",
};

export default function LandingPage() {
  return <LandingShowcase />;
}
