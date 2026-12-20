"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  Check,
  Clipboard,
  Pause,
  Play,
  Radio,
  Search,
  Trash2,
  X,
} from "lucide-react";
import type {
  NormalizedAzarkEvent,
  StreamConnectionStatus,
} from "@/context/AzarkStreamContext";
import { SegmentedControl } from "@/components/segmented-control";
import styles from "./OperationalInspector.module.css";

export interface OperationalInspectorWorkspace {
  id: string;
  name: string;
}

export interface OperationalInspectorSelection {
  id: string;
  label: string;
  kind?: string | null;
  source?: string | null;
}

export interface OperationalInspectorConnection {
  status: StreamConnectionStatus;
  rttMs: number | null;
  lastError: string | null;
  traceId?: string | null;
}

export interface OperationalInspectorProps {
  events: readonly NormalizedAzarkEvent[];
  workspace: OperationalInspectorWorkspace | null;
  connection: OperationalInspectorConnection | null;
  selectedItem?: OperationalInspectorSelection | null;
  locale?: "en" | "fa";
  isDrawer?: boolean;
  onCloseDrawer?: () => void;
}

type InspectorTab = "context" | "stream";
type EventSeverity = string;

const TEXT = {
  en: {
    eyebrow: "SYSTEM EVENT STREAM",
    title: "Operational Inspector",
    context: "Context",
    stream: "Stream",
    close: "Close Operational Inspector drawer",
    workspace: "Active workspace",
    selection: "Selected item",
    connection: "Stream connection",
    provenance: "Context values are supplied by the active workspace and stream owner.",
    noWorkspace: "Workspace metadata was not provided.",
    noSelection: "No item is selected.",
    noConnection: "Connection metadata was not provided.",
    workspaceSource: "Provided by the active workspace",
    selectionSource: "Selection metadata",
    connectionSource: "Provided by the stream owner",
    status: "Status",
    latency: "Round-trip time",
    trace: "Trace ID",
    lastError: "Last connection error",
    unavailable: "Not available",
    filters: "Stream filters",
    search: "Search events",
    searchPlaceholder: "Filter by type, source, topic, or payload",
    severity: "Severity",
    topic: "Topic",
    allSeverities: "All severities",
    allTopics: "All topics",
    unclassified: "Unclassified",
    pause: "Pause stream",
    resume: "Resume stream",
    buffered: "buffered",
    clear: "Clear view",
    empty: "No matching events",
    emptyDescription: "Adjust the filters or wait for the next event.",
    source: "Source",
    copy: "Copy event JSON",
    copied: "Copied",
    copyFailed: "Could not copy event JSON",
    events: "events",
    milliseconds: "ms",
  },
  fa: {
    eyebrow: "جریان رویدادهای سیستم",
    title: "بازرس عملیاتی",
    context: "زمینه",
    stream: "جریان",
    close: "بستن کشوی بازرس عملیاتی",
    workspace: "فضای کاری فعال",
    selection: "مورد انتخاب‌شده",
    connection: "اتصال جریان",
    provenance: "مقادیر زمینه از فضای کاری فعال و مالک جریان دریافت می‌شوند.",
    noWorkspace: "فرادادهٔ فضای کاری ارائه نشده است.",
    noSelection: "هیچ موردی انتخاب نشده است.",
    noConnection: "فرادادهٔ اتصال ارائه نشده است.",
    workspaceSource: "ارائه‌شده توسط فضای کاری فعال",
    selectionSource: "فرادادهٔ انتخاب",
    connectionSource: "ارائه‌شده توسط مالک جریان",
    status: "وضعیت",
    latency: "زمان رفت‌وبرگشت",
    trace: "شناسهٔ ردگیری",
    lastError: "آخرین خطای اتصال",
    unavailable: "در دسترس نیست",
    filters: "فیلترهای جریان",
    search: "جست‌وجوی رویدادها",
    searchPlaceholder: "فیلتر بر اساس نوع، منبع، موضوع یا داده",
    severity: "شدت",
    topic: "موضوع",
    allSeverities: "همهٔ شدت‌ها",
    allTopics: "همهٔ موضوع‌ها",
    unclassified: "دسته‌بندی‌نشده",
    pause: "مکث جریان",
    resume: "ادامهٔ جریان",
    buffered: "ذخیره‌شده",
    clear: "پاک‌کردن نمای فعلی",
    empty: "رویداد منطبقی نیست",
    emptyDescription: "فیلترها را تغییر دهید یا منتظر رویداد بعدی بمانید.",
    source: "منبع",
    copy: "کپی JSON رویداد",
    copied: "کپی شد",
    copyFailed: "کپی JSON رویداد انجام نشد",
    events: "رویداد",
    milliseconds: "میلی‌ثانیه",
  },
} as const;

function payloadText(payload: Record<string, unknown>): string {
  try {
    return JSON.stringify(payload) ?? "";
  } catch {
    return "";
  }
}

function stringValue(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function eventSeverity(event: NormalizedAzarkEvent): EventSeverity {
  return (
    stringValue(event.payload.severity) ??
    stringValue(event.payload.level) ??
    "unclassified"
  ).toLowerCase();
}

function eventTopic(event: NormalizedAzarkEvent): string {
  const explicitTopic = stringValue(event.payload.topic);
  if (explicitTopic) return explicitTopic;
  return event.eventType.split(/[.:/]/, 1)[0] || event.eventType;
}

function formatTimestamp(rawTimestamp: string, locale: "en" | "fa"): string {
  const date = new Date(rawTimestamp);
  if (Number.isNaN(date.getTime())) return rawTimestamp;
  return new Intl.DateTimeFormat(locale === "fa" ? "fa-IR" : "en-GB", {
    timeZone: "Asia/Tehran",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

function statusLabel(status: StreamConnectionStatus, locale: "en" | "fa"): string {
  if (locale === "fa") {
    const labels: Record<StreamConnectionStatus, string> = {
      CONNECTED: "متصل",
      CONNECTING: "در حال اتصال",
      RECONNECTING: "اتصال مجدد",
      DISCONNECTED: "قطع",
    };
    return labels[status];
  }
  return status.toLowerCase().replaceAll("_", " ");
}

export default function OperationalInspector({
  events,
  workspace,
  connection,
  selectedItem = null,
  locale = "en",
  isDrawer = false,
  onCloseDrawer,
}: OperationalInspectorProps) {
  const text = TEXT[locale];
  const [activeTab, setActiveTab] = useState<InspectorTab>("context");
  const [eventSearch, setEventSearch] = useState("");
  const [severityFilter, setSeverityFilter] = useState("");
  const [topicFilter, setTopicFilter] = useState("");
  const [isPaused, setIsPaused] = useState(false);
  const [pausedEvents, setPausedEvents] = useState<readonly NormalizedAzarkEvent[]>([]);
  const [observedEvents, setObservedEvents] = useState(events);
  const [pausedEventIds, setPausedEventIds] = useState<ReadonlySet<string>>(new Set());
  const [hiddenEventIds, setHiddenEventIds] = useState<ReadonlySet<string>>(new Set());
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [copyError, setCopyError] = useState(false);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (isDrawer) closeButtonRef.current?.focus();
  }, [isDrawer]);

  if (isPaused && events !== observedEvents) {
    const knownIds = new Set(pausedEvents.map((event) => event.id));
    const newEvents = events.filter((event) => !knownIds.has(event.id));
    setPausedEvents(newEvents.length ? [...newEvents, ...pausedEvents] : pausedEvents);
    setObservedEvents(events);
  }

  const visibleEvents = isPaused ? pausedEvents : events;
  const displayedEvents = useMemo(
    () => visibleEvents.filter((event) => !hiddenEventIds.has(event.id)),
    [visibleEvents, hiddenEventIds]
  );
  const severities = useMemo(
    () => [...new Set(displayedEvents.map(eventSeverity))].sort(),
    [displayedEvents]
  );
  const topics = useMemo(
    () => [...new Set(displayedEvents.map(eventTopic))].sort((a, b) => a.localeCompare(b)),
    [displayedEvents]
  );
  const filteredEvents = useMemo(() => {
    const query = eventSearch.trim().toLocaleLowerCase(locale);
    return displayedEvents.filter((event) => {
      const severity = eventSeverity(event);
      const topic = eventTopic(event);
      if (severityFilter && severity !== severityFilter) return false;
      if (topicFilter && topic !== topicFilter) return false;
      if (!query) return true;
      return [
        event.eventType,
        event.source,
        severity,
        topic,
        payloadText(event.payload),
      ].some((value) => value.toLocaleLowerCase(locale).includes(query));
    });
  }, [displayedEvents, eventSearch, locale, severityFilter, topicFilter]);
  const bufferedCount = isPaused
    ? pausedEvents.filter((event) => !pausedEventIds.has(event.id)).length
    : 0;

  const handlePause = useCallback(() => {
    setPausedEventIds(new Set(events.map((event) => event.id)));
    setPausedEvents(events);
    setObservedEvents(events);
    setIsPaused(true);
  }, [events]);

  const handleResume = useCallback(() => {
    setIsPaused(false);
    setPausedEvents([]);
    setPausedEventIds(new Set());
  }, []);

  const handleClearView = useCallback(() => {
    setHiddenEventIds(new Set(visibleEvents.map((event) => event.id)));
  }, [visibleEvents]);

  const handleCopy = useCallback(async (event: NormalizedAzarkEvent) => {
    try {
      await navigator.clipboard.writeText(JSON.stringify(event, null, 2));
      setCopiedId(event.id);
      setCopyError(false);
      window.setTimeout(
        () => setCopiedId((current) => (current === event.id ? null : current)),
        1500
      );
    } catch {
      setCopyError(true);
    }
  }, []);

  return (
    <section
      className={styles.inspector}
      dir={locale === "fa" ? "rtl" : "ltr"}
      aria-label={`${text.eyebrow} / ${text.title}`}
    >
      <header className={styles.header}>
        <div className={styles.heading}>
          <span className={styles.mark} aria-hidden="true">
            <Radio size={17} />
          </span>
          <div className={styles.titleGroup}>
            <p className={styles.eyebrow}>{text.eyebrow}</p>
            <h2 className={styles.title}>{text.title}</h2>
          </div>
          <span className={styles.count} aria-label={`${filteredEvents.length} ${text.events}`}>
            {filteredEvents.length}
          </span>
        </div>
        {isDrawer && onCloseDrawer && (
          <button
            ref={closeButtonRef}
            className={styles.iconButton}
            type="button"
            onClick={onCloseDrawer}
            aria-label={text.close}
            title={text.close}
          >
            <X size={17} aria-hidden="true" />
          </button>
        )}
      </header>

      <div className={styles.tabs}>
        <SegmentedControl
          selectionRole="tab"
          value={activeTab}
          onChange={(value) => {
            if (value === "context" || value === "stream") setActiveTab(value);
          }}
          aria-label={text.title}
          options={[
            {
              value: "context",
              label: text.context,
              icon: <Activity size={15} aria-hidden="true" />,
              id: "operational-inspector-tab-context",
              controls: "operational-inspector-panel-context",
            },
            {
              value: "stream",
              label: text.stream,
              icon: <Radio size={15} aria-hidden="true" />,
              id: "operational-inspector-tab-stream",
              controls: "operational-inspector-panel-stream",
            },
          ]}
        />
      </div>

      <div
        id="operational-inspector-panel-context"
        className={styles.panel}
        role="tabpanel"
        aria-labelledby="operational-inspector-tab-context"
        tabIndex={0}
        hidden={activeTab !== "context"}
      >
          <div className={styles.contextContent}>
            <p className={styles.provenance}>{text.provenance}</p>
            <section className={styles.metadataCard} aria-labelledby="inspector-workspace-label">
              <h3 id="inspector-workspace-label" className={styles.metadataHeading}>{text.workspace}</h3>
              {workspace ? (
                <dl className={styles.metadataList}>
                  <div><dt>{text.workspace}</dt><dd>{workspace.name}</dd></div>
                  <div><dt>ID</dt><dd className={styles.mono}>{workspace.id}</dd></div>
                </dl>
              ) : <p className={styles.emptyMetadata}>{text.noWorkspace}</p>}
              <p className={styles.provenanceSource}>{text.workspaceSource}</p>
            </section>

            <section className={styles.metadataCard} aria-labelledby="inspector-selection-label">
              <h3 id="inspector-selection-label" className={styles.metadataHeading}>{text.selection}</h3>
              {selectedItem ? (
                <dl className={styles.metadataList}>
                  <div><dt>{text.selection}</dt><dd>{selectedItem.label}</dd></div>
                  <div><dt>ID</dt><dd className={styles.mono}>{selectedItem.id}</dd></div>
                  {selectedItem.kind && <div><dt>Type</dt><dd>{selectedItem.kind}</dd></div>}
                  {selectedItem.source && <div><dt>{text.source}</dt><dd>{selectedItem.source}</dd></div>}
                </dl>
              ) : <p className={styles.emptyMetadata}>{text.noSelection}</p>}
              <p className={styles.provenanceSource}>{text.selectionSource}</p>
            </section>

            <section className={styles.metadataCard} aria-labelledby="inspector-connection-label">
              <h3 id="inspector-connection-label" className={styles.metadataHeading}>{text.connection}</h3>
              {connection ? (
                <dl className={styles.metadataList}>
                  <div>
                    <dt>{text.status}</dt>
                    <dd>
                      <span className={`${styles.connectionStatus} ${styles[`status_${connection.status.toLowerCase()}`]}`}>
                        <span className={styles.statusDot} aria-hidden="true" />
                        {statusLabel(connection.status, locale)}
                      </span>
                    </dd>
                  </div>
                  <div>
                    <dt>{text.latency}</dt>
                    <dd>{connection.rttMs === null ? text.unavailable : `${connection.rttMs} ${text.milliseconds}`}</dd>
                  </div>
                  {connection.traceId && <div><dt>{text.trace}</dt><dd className={styles.mono}>{connection.traceId}</dd></div>}
                  {connection.lastError && <div><dt>{text.lastError}</dt><dd className={styles.errorText}>{connection.lastError}</dd></div>}
                </dl>
              ) : <p className={styles.emptyMetadata}>{text.noConnection}</p>}
              <p className={styles.provenanceSource}>{text.connectionSource}</p>
            </section>
          </div>
      </div>
      <div
        id="operational-inspector-panel-stream"
        className={styles.panel}
        role="tabpanel"
        aria-labelledby="operational-inspector-tab-stream"
        tabIndex={0}
        hidden={activeTab !== "stream"}
      >
          <div className={styles.streamContent}>
            <div className={styles.filterBlock}>
              <label className={styles.searchLabel} htmlFor="operational-inspector-search">{text.search}</label>
              <div className={styles.searchWrap}>
                <Search className={styles.searchIcon} size={15} aria-hidden="true" />
                <input
                  id="operational-inspector-search"
                  className={styles.searchInput}
                  type="search"
                  value={eventSearch}
                  onChange={(event) => setEventSearch(event.target.value)}
                  placeholder={text.searchPlaceholder}
                />
              </div>
              <div className={styles.selectRow}>
                <label className={styles.selectField}>
                  <span>{text.severity}</span>
                  <select value={severityFilter} onChange={(event) => setSeverityFilter(event.target.value)}>
                    <option value="">{text.allSeverities}</option>
                    {severities.map((severity) => (
                      <option key={severity} value={severity}>
                        {severity === "unclassified" ? text.unclassified : severity}
                      </option>
                    ))}
                  </select>
                </label>
                <label className={styles.selectField}>
                  <span>{text.topic}</span>
                  <select value={topicFilter} onChange={(event) => setTopicFilter(event.target.value)}>
                    <option value="">{text.allTopics}</option>
                    {topics.map((topic) => <option key={topic} value={topic}>{topic}</option>)}
                  </select>
                </label>
              </div>
            </div>

            <div className={styles.streamToolbar}>
              <div className={styles.streamActions}>
                <button
                  className={styles.actionButton}
                  type="button"
                  onClick={isPaused ? handleResume : handlePause}
                  aria-pressed={isPaused}
                  aria-label={isPaused ? text.resume : text.pause}
                >
                  {isPaused ? <Play size={14} aria-hidden="true" /> : <Pause size={14} aria-hidden="true" />}
                  {isPaused ? text.resume : text.pause}
                  {bufferedCount > 0 && <span className={styles.bufferCount}>{bufferedCount} {text.buffered}</span>}
                </button>
                <button
                  className={styles.actionButton}
                  type="button"
                  onClick={handleClearView}
                  aria-label={text.clear}
                >
                  <Trash2 size={14} aria-hidden="true" />
                  {text.clear}
                </button>
              </div>
              <span className={styles.resultCount}>{filteredEvents.length} {text.events}</span>
            </div>

            <div className={styles.eventList} aria-live={isPaused ? "off" : "polite"} aria-relevant="additions">
              {filteredEvents.length === 0 ? (
                <div className={styles.emptyState} role="status">
                  <Radio size={20} aria-hidden="true" />
                  <strong>{text.empty}</strong>
                  <span>{text.emptyDescription}</span>
                </div>
              ) : filteredEvents.map((event) => {
                const severity = eventSeverity(event);
                return (
                  <article className={styles.eventCard} key={event.id}>
                    <div className={styles.eventHeader}>
                      <div className={styles.eventLabels}>
                        <span className={styles.eventType}>{event.eventType}</span>
                        <span className={`${styles.severity} ${styles[`severity_${severity}`] ?? ""}`}>
                          {severity === "unclassified" ? text.unclassified : severity}
                        </span>
                      </div>
                      <time className={styles.timestamp} dateTime={event.timestamp}>
                        {formatTimestamp(event.timestamp, locale)}
                      </time>
                    </div>
                    <dl className={styles.eventMetadata}>
                      <div><dt>{text.topic}</dt><dd>{eventTopic(event)}</dd></div>
                      <div><dt>{text.source}</dt><dd>{event.source}</dd></div>
                    </dl>
                    <pre className={styles.payload}>{payloadText(event.payload) || "{}"}</pre>
                    <button
                      className={styles.copyButton}
                      type="button"
                      onClick={() => void handleCopy(event)}
                      aria-label={copiedId === event.id ? text.copied : text.copy}
                    >
                      {copiedId === event.id ? <Check size={14} aria-hidden="true" /> : <Clipboard size={14} aria-hidden="true" />}
                      {copiedId === event.id ? text.copied : text.copy}
                    </button>
                  </article>
                );
              })}
            </div>
            <p className={styles.srOnly} role="status" aria-live="polite">
              {copyError ? text.copyFailed : copiedId ? text.copied : ""}
            </p>
          </div>
      </div>
    </section>
  );
}
