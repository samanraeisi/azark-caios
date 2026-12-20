"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import {
  ArrowUpRight,
  LockKeyhole,
  Network,
  ScrollText,
  ShieldCheck,
} from "lucide-react";
import { useTheme } from "@/components/theme/ThemeProvider";
import { FloatingCapsuleNav } from "@/components/floating-capsule-nav";
import { HeroAiTerminal } from "@/components/hero-ai-terminal";
import { BentoLiveUi } from "@/components/bento-live-ui";
import styles from "./LandingShowcase.module.css";

type Locale = "en" | "fa";
type SecurityView = "security" | "sovereignty";

const COPY = {
  en: {
    navArchitecture: "Architecture",
    navSecurity: "Security",
    themeLabel: "Theme",
    light: "Light",
    dark: "Dark",
    languageLabel: "Language",
    switchLanguage: "Switch language to Persian",
    enter: "Open AZARK OS",
    eyebrow: "A LOCAL-FIRST CONTROL PLANE",
    headline: "Complex work, under your control.",
    intro:
      "AZARK OS brings orchestration, tools, memory, and governance into one hybrid workspace—while keeping the owner in charge of every boundary.",
    explore: "Explore the architecture",
    previewEyebrow: "A CLEAR PATH FROM INTENT TO ACTION",
    previewTitle: "Governance is part of the design.",
    previewNote: "Architecture preview · Illustrative, not live system state",
    flow: [
      { title: "Owner intent", detail: "A request enters the workspace" },
      { title: "Plan & review", detail: "Actions stay inspectable" },
      { title: "Policy boundary", detail: "Owner approval when required" },
      { title: "Controlled execution", detail: "Tools run through the BFF" },
    ],
    architectureEyebrow: "BUILT AROUND CLEAR BOUNDARIES",
    architectureTitle: "Five pillars. One coherent workspace.",
    architectureIntro:
      "A deliberate architecture for work that needs context, useful tools, and explicit control—not a collection of disconnected agents.",
    pillars: [
      {
        title: "Local-first orchestration",
        detail:
          "Coordinate work from an operator workspace designed to keep the owner and local environment in the loop.",
      },
      {
        title: "A hybrid workspace",
        detail:
          "Bring chat, code, memory, graphs, and operational views together without hiding their distinct responsibilities.",
      },
      {
        title: "Deterministic Zero-Trust governance",
        detail:
          "Route privileged actions through explicit policy checks and a fail-closed approval boundary.",
      },
      {
        title: "Owner-controlled access",
        detail:
          "Protect the workspace with local owner authentication before protected operations are available.",
      },
      {
        title: "Traceable operations",
        detail:
          "Keep operational events and approval trails visible for review instead of implying invisible automation.",
      },
    ],
    securityEyebrow: "SECURITY & SOVEREIGNTY",
    securityTitle: "Authority stays with the owner.",
    securityIntro:
      "AZARK makes the trust boundary visible: authenticate locally, keep server credentials on the server, and fail closed when checks cannot be satisfied.",
    securityTab: "Security",
    sovereigntyTab: "Sovereignty",
    securityPoints: [
      {
        title: "Local owner authentication",
        detail:
          "Protected workspace operations remain gated until the configured owner has authenticated.",
      },
      {
        title: "Fail-closed BFF",
        detail:
          "The server-side BFF keeps backend credentials out of browser code and does not turn a failed check into success.",
      },
      {
        title: "Auditable policy boundary",
        detail:
          "Privileged actions can require explicit approval, with operational and Sentinel audit trails available for review.",
      },
    ],
    sovereigntyPoints: [
      {
        title: "Owner-led operation",
        detail:
          "The operator remains the decision-maker; delegated work does not remove the owner’s approval boundary.",
      },
      {
        title: "Local-first workspace",
        detail:
          "AZARK is built as a browser-based local operator console, with a controlled server boundary for backend communication.",
      },
      {
        title: "Inspectable system structure",
        detail:
          "Architecture, activity, and policy surfaces are presented as explicit workspace views—not fabricated health scores.",
      },
    ],
    callout: "The system should make its boundaries easier to understand.",
    footerLabel: "A considered control plane for complex work.",
    footerWorkspace: "Go to workspace",
    footerArchitecture: "Repository overview",
    footerTop: "Back to top",
    footerCopyright: "AZARK OS",
  },
  fa: {
    navArchitecture: "معماری",
    navSecurity: "امنیت",
    themeLabel: "پوسته",
    light: "روشن",
    dark: "تیره",
    languageLabel: "زبان",
    switchLanguage: "تغییر زبان به انگلیسی",
    enter: "ورود به AZARK OS",
    eyebrow: "صفحهٔ کنترل با رویکرد محلی",
    headline: "کار پیچیده، با اختیار شما.",
    intro:
      "AZARK OS هماهنگ‌سازی، ابزارها، حافظه و حاکمیت را در یک فضای کاری ترکیبی گرد هم می‌آورد؛ در حالی که اختیار هر مرز همچنان در دست مالک است.",
    explore: "کاوش معماری",
    previewEyebrow: "مسیر روشن از خواسته تا اقدام",
    previewTitle: "حاکمیت، بخشی از طراحی است.",
    previewNote: "پیش‌نمایش معماری · نمایشی، نه وضعیت زندهٔ سامانه",
    flow: [
      { title: "درخواست مالک", detail: "درخواست وارد فضای کاری می‌شود" },
      { title: "طرح و بازبینی", detail: "اقدام‌ها قابل بررسی می‌مانند" },
      { title: "مرز سیاست", detail: "در صورت نیاز، تأیید مالک" },
      { title: "اجرای کنترل‌شده", detail: "ابزارها از مسیر BFF اجرا می‌شوند" },
    ],
    architectureEyebrow: "بر پایهٔ مرزهای روشن",
    architectureTitle: "پنج ستون؛ یک فضای کاری منسجم.",
    architectureIntro:
      "معماری سنجیده برای کاری که به زمینه، ابزارهای مفید و کنترل صریح نیاز دارد؛ نه مجموعه‌ای از عامل‌های جدا از هم.",
    pillars: [
      {
        title: "هماهنگ‌سازی با اولویت محلی",
        detail:
          "هماهنگی کار از فضای اپراتوری که مالک و محیط محلی را در جریان نگه می‌دارد.",
      },
      {
        title: "فضای کاری ترکیبی",
        detail:
          "گفت‌وگو، کد، حافظه، نمودارها و نماهای عملیاتی را کنار هم قرار می‌دهد، بی‌آنکه مسئولیت‌هایشان را پنهان کند.",
      },
      {
        title: "حاکمیت قطعی Zero-Trust",
        detail:
          "اقدام‌های دارای دسترسی ویژه از بررسی صریح سیاست و مرز تأیید fail-closed عبور می‌کنند.",
      },
      {
        title: "دسترسی در اختیار مالک",
        detail:
          "پیش از دسترسی به عملیات محافظت‌شده، فضای کاری با احراز هویت محلی مالک محافظت می‌شود.",
      },
      {
        title: "عملیات قابل‌پیگیری",
        detail:
          "رویدادهای عملیاتی و مسیر تأیید برای بازبینی آشکار می‌مانند؛ نه اینکه خودکارسازی نامرئی وانمود شود.",
      },
    ],
    securityEyebrow: "امنیت و حاکمیت",
    securityTitle: "اختیار در دست مالک می‌ماند.",
    securityIntro:
      "AZARK مرز اعتماد را آشکار می‌کند: احراز هویت محلی، نگهداری اعتبارنامه‌های سرور در سمت سرور و توقف امن در صورت برآورده‌نشدن بررسی‌ها.",
    securityTab: "امنیت",
    sovereigntyTab: "حاکمیت",
    securityPoints: [
      {
        title: "احراز هویت محلی مالک",
        detail:
          "تا زمانی که مالک پیکربندی‌شده احراز هویت نکند، عملیات محافظت‌شدهٔ فضای کاری در دسترس نیستند.",
      },
      {
        title: "BFF با رویکرد fail-closed",
        detail:
          "BFF سمت سرور اعتبارنامه‌های backend را از کد مرورگر دور نگه می‌دارد و بررسی ناموفق را موفق جلوه نمی‌دهد.",
      },
      {
        title: "مرز سیاستِ قابل ممیزی",
        detail:
          "اقدام‌های ویژه می‌توانند به تأیید صریح نیاز داشته باشند؛ مسیرهای ممیزی عملیاتی و Sentinel برای بازبینی در دسترس‌اند.",
      },
    ],
    sovereigntyPoints: [
      {
        title: "عملیات با محوریت مالک",
        detail:
          "تصمیم‌گیرنده اپراتور است؛ واگذاری کار، مرز تأیید مالک را حذف نمی‌کند.",
      },
      {
        title: "فضای کاری با اولویت محلی",
        detail:
          "AZARK به‌عنوان کنسول محلی اپراتور در مرورگر ساخته شده و برای ارتباط با backend از مرز کنترل‌شدهٔ سرور استفاده می‌کند.",
      },
      {
        title: "ساختار قابل بررسی سامانه",
        detail:
          "معماری، فعالیت و سیاست در نماهای روشن فضای کاری ارائه می‌شوند، نه به شکل امتیازهای ساختگی سلامت.",
      },
    ],
    callout: "سامانه باید درک مرزهای خود را آسان‌تر کند.",
    footerLabel: "صفحهٔ کنترلی سنجیده برای کار پیچیده.",
    footerWorkspace: "رفتن به فضای کاری",
    footerArchitecture: "نمای کلی مخزن",
    footerTop: "بازگشت به بالا",
    footerCopyright: "AZARK OS",
  },
} as const;

const SECURITY_ICONS = [LockKeyhole, ShieldCheck, ScrollText];
const subscribeToHydration = () => () => {};
const getHydratedSnapshot = () => true;
const getServerHydrationSnapshot = () => false;

export default function LandingShowcase() {
  const [locale, setLocale] = useState<Locale>("fa");
  const [securityView, setSecurityView] = useState<SecurityView>("security");
  const { resolvedTheme, setTheme } = useTheme();
  const isHydrated = useSyncExternalStore(
    subscribeToHydration,
    getHydratedSnapshot,
    getServerHydrationSnapshot
  );
  const isDark = isHydrated && resolvedTheme === "dark";
  const isFa = locale === "fa";
  const copy = COPY[locale];
  const securityPoints =
    securityView === "security" ? copy.securityPoints : copy.sovereigntyPoints;

  useEffect(() => {
    let nextLocale: Locale = "fa";
    try {
      const storedLocale = window.localStorage.getItem("azark_ui_locale");
      if (storedLocale === "en" || storedLocale === "fa") nextLocale = storedLocale;
    } catch {
      nextLocale = "fa";
    }

    document.documentElement.lang = nextLocale;
    document.documentElement.dir = nextLocale === "fa" ? "rtl" : "ltr";
    const localeTimer = window.setTimeout(() => setLocale(nextLocale), 0);
    return () => window.clearTimeout(localeTimer);
  }, []);

  const toggleLocale = () => {
    const nextLocale: Locale = locale === "fa" ? "en" : "fa";
    setLocale(nextLocale);
    document.documentElement.lang = nextLocale;
    document.documentElement.dir = nextLocale === "fa" ? "rtl" : "ltr";
    try {
      window.localStorage.setItem("azark_ui_locale", nextLocale);
    } catch {
      // Ignore storage restrictions.
    }
  };

  const toggleTheme = () => {
    setTheme(isDark ? "light" : "dark");
  };

  return (
    <div className={styles.page} dir={isFa ? "rtl" : "ltr"}>
      <a className={styles.skipLink} href="#main-content">
        {isFa ? "رفتن به محتوای اصلی" : "Skip to main content"}
      </a>
      <FloatingCapsuleNav
        brand="AZARK OS"
        links={[
          { label: copy.navArchitecture, href: "#architecture" },
          { label: copy.navSecurity, href: "#security" },
        ]}
        cta={{ label: copy.enter, href: "/" }}
        themeLabel={`${copy.themeLabel}: ${isDark ? copy.dark : copy.light}`}
        themeValue={isDark ? copy.dark : copy.light}
        onToggleTheme={toggleTheme}
        localeTarget={isFa ? "EN" : "FA"}
        localeLabel={copy.switchLanguage}
        onToggleLocale={toggleLocale}
      />

      <main id="main-content">
        <div id="top">
          <HeroAiTerminal
            eyebrow={copy.eyebrow}
            title={copy.headline}
            lede={copy.intro}
            prompt={isFa ? "درخواست مالک → اجرای کنترل‌شده" : "Owner intent → governed execution"}
            plan={copy.flow.map((step) => ({ kind: "think" as const, text: `${step.title} — ${step.detail}` }))}
            primaryCta={{ label: copy.enter, href: "/" }}
            secondaryCta={{ label: copy.explore, href: "#architecture" }}
          />
        </div>

        <div id="architecture">
          <BentoLiveUi
            eyebrow={copy.architectureEyebrow}
            title={copy.architectureTitle}
            lede={copy.architectureIntro}
            items={copy.pillars.map((pillar, index) => ({
              title: pillar.title,
              description: pillar.detail,
              label: `0${index + 1}`,
            }))}
          />
        </div>

        <section className={styles.security} id="security" aria-labelledby="security-title">
          <div className={styles.securityInner}>
            <div className={styles.securityIntro}>
              <p className={styles.eyebrow}>{copy.securityEyebrow}</p>
              <h2 id="security-title">{copy.securityTitle}</h2>
              <p>{copy.securityIntro}</p>
              <p className={styles.securityCallout}>
                <ShieldCheck size={18} aria-hidden="true" />
                <span>{copy.callout}</span>
              </p>
            </div>

            <div className={styles.securityPanel}>
              <div className={styles.securityTabs} aria-label={copy.securityEyebrow}>
                <button
                  type="button"
                  className={securityView === "security" ? styles.selectedTab : styles.tab}
                  aria-pressed={securityView === "security"}
                  onClick={() => setSecurityView("security")}
                >
                  {copy.securityTab}
                </button>
                <button
                  type="button"
                  className={securityView === "sovereignty" ? styles.selectedTab : styles.tab}
                  aria-pressed={securityView === "sovereignty"}
                  onClick={() => setSecurityView("sovereignty")}
                >
                  {copy.sovereigntyTab}
                </button>
              </div>
              <ul className={styles.securityList}>
                {securityPoints.map((point, index) => {
                  const Icon = SECURITY_ICONS[index];
                  return (
                    <li key={point.title}>
                      <span className={styles.securityIcon} aria-hidden="true">
                        <Icon size={18} strokeWidth={1.8} />
                      </span>
                      <div>
                        <h3>{point.title}</h3>
                        <p>{point.detail}</p>
                      </div>
                    </li>
                  );
                })}
              </ul>
            </div>
          </div>
        </section>
      </main>

      <footer className={styles.footer}>
        <div className={styles.footerInner}>
          <div className={styles.footerBrand}>
            <Link href="/" className={styles.footerLogo}>
              <span className={styles.brandMark} aria-hidden="true">
                <Network size={18} strokeWidth={1.8} />
              </span>
              <span>AZARK OS</span>
            </Link>
            <p>{copy.footerLabel}</p>
          </div>
          <nav className={styles.footerLinks} aria-label={isFa ? "پیوندهای پایانی" : "Footer links"}>
            <Link href="/">{copy.footerWorkspace}</Link>
            <a
              href="https://github.com/samanraeisi/roadmap_os"
              target="_blank"
              rel="noreferrer"
            >
              {copy.footerArchitecture}
              <ArrowUpRight size={14} aria-hidden="true" />
            </a>
            <a href="#main-content">{copy.footerTop}</a>
          </nav>
          <span className={styles.footerCopyright}>{copy.footerCopyright}</span>
        </div>
      </footer>
    </div>
  );
}
