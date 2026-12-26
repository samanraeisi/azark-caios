"use client";

import { useEffect, useRef, useState } from "react";
import {
  BookOpen,
  Brain,
  Loader2,
  Network,
  Search,
} from "lucide-react";
import { useAzarkLocale } from "@/context/AzarkLocaleContext";
import { SearchCommand } from "@/components/search-command";
import { SegmentedControl } from "@/components/segmented-control";
import { ExpandableTable } from "@/components/expandable-table";
import { EmptyPlaceholder, InlineAlert, StatusBadge } from "@/components/ui/primitives";
import { Button } from "@/components/ui/button";
import { bffFetch } from "@/lib/bff/clientFetch";
import { searchNomadVault } from "@/services/nomadApi";
import {
  fetchCodebaseGraph,
  fetchCodebaseSnippet,
  type CodebaseGraphNode,
  type CodebaseSnippetResponse,
} from "@/services/codebaseGraphApi";
import type { NomadSearchResultItem } from "@/types/nomad";

type SearchSource = "kiwix" | "nomad" | "codebase";

interface KiwixMatch {
  archive?: string;
  title?: string;
}

interface KiwixSearchResponse {
  archives_searched?: number;
  matches?: KiwixMatch[];
  article_title?: string;
  article_excerpt?: string;
}

interface KiwixSearchRow {
  id: string;
  archive?: string;
  title: string;
  excerpt?: string;
}

type SearchResults =
  | { source: "kiwix"; query: string; rows: KiwixSearchRow[]; archivesSearched?: number }
  | { source: "nomad"; query: string; rows: NomadSearchResultItem[]; totalMatches: number }
  | { source: "codebase"; query: string; rows: CodebaseGraphNode[]; totalNodes: number };

export default function KnowledgeSourcesConsole() {
  const { locale } = useAzarkLocale();
  const isFa = locale === "fa";
  const [isCommandOpen, setIsCommandOpen] = useState(false);
  const [searchSource, setSearchSource] = useState<SearchSource>("kiwix");
  const [searchResults, setSearchResults] = useState<SearchResults | null>(null);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [snippetCache, setSnippetCache] = useState<Record<string, CodebaseSnippetResponse>>({});
  const [snippetLoadingId, setSnippetLoadingId] = useState<string | null>(null);
  const searchControllerRef = useRef<AbortController | null>(null);
  const snippetControllersRef = useRef(new Map<string, AbortController>());

  useEffect(() => {
    const snippetControllers = snippetControllersRef.current;
    return () => {
      searchControllerRef.current?.abort();
      snippetControllers.forEach((controller) => controller.abort());
      snippetControllers.clear();
    };
  }, []);

  const runDomainSearch = async (rawQuery: string) => {
    const query = rawQuery.trim();
    if (!query || searching) return;
    searchControllerRef.current?.abort();
    const controller = new AbortController();
    searchControllerRef.current = controller;
    setSearching(true);
    setSearchError(null);
    setSearchResults(null);

    try {
      if (searchSource === "kiwix") {
        const params = new URLSearchParams({ q: query, limit: "6", include_excerpt: "true" });
        const response = await bffFetch<KiwixSearchResponse>(
          `/api/knowledge/kiwix/search?${params.toString()}`,
          { method: "GET", signal: controller.signal }
        );
        const matches = Array.isArray(response.matches) ? response.matches : [];
        const rows: KiwixSearchRow[] = matches.map((match, index) => ({
          id: `${match.archive ?? "archive"}:${index}`,
          archive: match.archive,
          title: match.title || (isFa ? "بدون عنوان" : "Untitled result"),
          excerpt: index === 0 ? response.article_excerpt : undefined,
        }));
        if (rows.length === 0 && response.article_excerpt) {
          rows.push({
            id: "article-excerpt",
            title: response.article_title || (isFa ? "بریده مقاله" : "Article excerpt"),
            excerpt: response.article_excerpt,
          });
        }
        setSearchResults({
          source: "kiwix",
          query,
          rows,
          archivesSearched: response.archives_searched,
        });
      } else if (searchSource === "nomad") {
        const response = await searchNomadVault(query, 5);
        const rows = [
          ...(Array.isArray(response.document_results) ? response.document_results : []),
          ...(Array.isArray(response.vector_results) ? response.vector_results : []),
        ];
        setSearchResults({
          source: "nomad",
          query,
          rows,
          totalMatches: response.total_matches,
        });
      } else {
        const response = await fetchCodebaseGraph({
          mode: "architecture",
          search: query,
          maxNodes: 25,
          signal: controller.signal,
        });
        setSearchResults({
          source: "codebase",
          query,
          rows: Array.isArray(response.nodes) ? response.nodes : [],
          totalNodes: response.stats.returned_nodes,
        });
      }
    } catch (error: unknown) {
      if (controller.signal.aborted) return;
      setSearchResults(null);
      setSearchError(error instanceof Error ? error.message : isFa ? "جستجو ناموفق بود." : "Search failed.");
    } finally {
      if (searchControllerRef.current === controller) {
        searchControllerRef.current = null;
        setSearching(false);
      }
    }
  };

  const loadSnippetForExpandedNode = (expandedIds: string[]) => {
    if (searchResults?.source !== "codebase") return;
    const nodeId = expandedIds.at(-1);
    if (!nodeId || snippetCache[nodeId] || snippetControllersRef.current.has(nodeId)) return;
    const node = searchResults.rows.find((row) => String(row.id) === nodeId);
    if (!node?.file_path) return;
    const controller = new AbortController();
    snippetControllersRef.current.set(nodeId, controller);
    setSnippetLoadingId(nodeId);
    void fetchCodebaseSnippet({
      filePath: node.file_path,
      startLine: node.start_line,
      endLine: node.end_line,
      signal: controller.signal,
    })
      .then((snippet) => {
        if (!controller.signal.aborted) {
          setSnippetCache((previous) => ({ ...previous, [nodeId]: snippet }));
        }
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) {
          setSearchError(error instanceof Error ? error.message : isFa ? "خواندن قطعه کد ناموفق بود." : "Unable to load source snippet.");
        }
      })
      .finally(() => {
        snippetControllersRef.current.delete(nodeId);
        setSnippetLoadingId((current) => current === nodeId ? null : current);
      });
  };

  const searchLabel = searchSource === "kiwix"
    ? isFa ? "جستجو در Kiwix" : "Search Kiwix"
    : searchSource === "nomad"
      ? isFa ? "جستجو در Nomad" : "Search Nomad"
      : isFa ? "جستجوی قطعه کد" : "Search codebase snippets";

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-canvas text-foreground">
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border-subtle bg-surface px-4 py-3">
        <div className="flex min-w-0 items-center gap-3">
          <div className="grid size-9 shrink-0 place-items-center rounded-md border border-border-subtle bg-surface-elevated text-primary">
            <BookOpen className="size-4" aria-hidden="true" />
          </div>
          <div className="min-w-0">
            <h1 className="truncate text-sm font-semibold">
              {isFa ? "منابع آفلاین" : "Offline Sources"}
            </h1>
            <p className="mt-0.5 truncate text-xs text-muted-foreground">
              {isFa ? "جستجو در آرشیوها، حافظه محلی و قطعه‌های کد" : "Search archives, local memory, and code snippets"}
            </p>
          </div>
        </div>
        <Button
          type="button"
          variant="outline"
          onClick={() => setIsCommandOpen(true)}
          className="min-h-11 shrink-0 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
        >
          <Search className="size-4" aria-hidden="true" />
          <span>{isFa ? "جستجوی منابع" : "Search sources"}</span>
        </Button>
      </header>

      <main className="min-h-0 flex-1 overflow-y-auto p-4 md:p-6">
        {searchError && <InlineAlert message={searchError} />}
        {searching && (
          <div className="flex items-center gap-2 rounded-md border border-border-subtle bg-surface p-3 text-sm text-muted-foreground" role="status" aria-live="polite">
            <Loader2 className="size-4 animate-spin text-primary" />
            <span>{isFa ? "در حال جستجو..." : "Searching selected source..."}</span>
          </div>
        )}
        {searchResults ? (
          <section aria-label={isFa ? "نتایج جستجو" : "Search results"} className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p dir="auto" className="min-w-0 break-words text-sm text-muted-foreground">
                {isFa ? `نتایج برای: ${searchResults.query}` : `Results for: ${searchResults.query}`}
              </p>
              <StatusBadge tone="neutral">
                {searchResults.source === "kiwix"
                  ? isFa ? `${searchResults.rows.length} نتیجه · ${searchResults.archivesSearched ?? "—"} آرشیو` : `${searchResults.rows.length} matches · ${searchResults.archivesSearched ?? "—"} archives`
                  : searchResults.source === "nomad"
                    ? isFa ? `${searchResults.totalMatches} نتیجه` : `${searchResults.totalMatches} matches`
                    : isFa ? `${searchResults.totalNodes} گره` : `${searchResults.totalNodes} nodes`}
              </StatusBadge>
            </div>
            {searchResults.rows.length === 0 ? (
              searchResults.source === "kiwix" && (searchResults.archivesSearched ?? 0) === 0 ? (
                <InlineAlert
                  message={
                    isFa
                      ? "سرویس آرشیو آفلاین Kiwix (azark-kiwix.service) خاموش است یا هیچ فایل ZIM بارگذاری نشده است. برای فعال‌سازی روی Linux اجرا کنید: systemctl --user start azark-kiwix.service"
                      : "Kiwix offline archive service (azark-kiwix.service) is currently offline or has no mounted ZIM archives. Start it on demand with: systemctl --user start azark-kiwix.service"
                  }
                />
              ) : (
                <EmptyPlaceholder
                  icon={<Search className="size-4" />}
                  title={isFa ? "نتیجه‌ای یافت نشد" : "No results found"}
                  description={isFa ? "منبع انتخاب‌شده برای این عبارت نتیجه‌ای برنگرداند." : "The selected source returned no matches for this query."}
                />
              )
            ) : searchResults.source === "kiwix" ? (
              <ExpandableTable<KiwixSearchRow>
                data={searchResults.rows}
                caption={isFa ? "نتایج Kiwix" : "Kiwix search results"}
                getRowId={(row) => row.id}
                columns={[
                  { key: "title", header: isFa ? "عنوان" : "Title", render: (row) => <span className="font-medium text-foreground">{row.title}</span> },
                  { key: "archive", header: isFa ? "آرشیو" : "Archive", render: (row) => row.archive || "—", narrowHide: true },
                ]}
                renderDetail={(row) => row.excerpt
                  ? <p dir="auto" className="whitespace-pre-wrap text-start text-xs leading-relaxed text-foreground">{row.excerpt}</p>
                  : <p className="text-xs text-muted-foreground">{isFa ? "برای این نتیجه بریده‌ای ارائه نشده است." : "No excerpt was returned for this match."}</p>}
                single
              />
            ) : searchResults.source === "nomad" ? (
              <ExpandableTable<NomadSearchResultItem>
                data={searchResults.rows}
                caption={isFa ? "نتایج خزانه Nomad" : "Nomad vault search results"}
                getRowId={(row) => `${row.type}:${row.id}`}
                columns={[
                  { key: "title", header: isFa ? "عنوان" : "Title", render: (row) => <span className="font-medium text-foreground">{row.title}</span> },
                  { key: "book", header: isFa ? "منبع" : "Source", render: (row) => row.book || row.source },
                  { key: "type", header: isFa ? "نوع" : "Type", render: (row) => row.type, narrowHide: true },
                ]}
                renderDetail={(row) => (
                  <div className="space-y-2">
                    {row.snippet && <p dir="auto" className="whitespace-pre-wrap text-start text-xs leading-relaxed text-foreground">{row.snippet}</p>}
                    {row.url && <a className="inline-flex min-h-11 items-center gap-2 text-xs text-primary underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary" href={row.url} target="_blank" rel="noreferrer">{isFa ? "باز کردن سند" : "Open document"} <span aria-hidden="true">↗</span></a>}
                  </div>
                )}
                single
              />
            ) : (
              <ExpandableTable<CodebaseGraphNode>
                data={searchResults.rows}
                caption={isFa ? "نتایج جستجوی کدبیس" : "Codebase search results"}
                getRowId={(row) => String(row.id)}
                rowLabel={(row) => `${row.qualified_name}, ${row.file_path}`}
                onExpandedChange={loadSnippetForExpandedNode}
                columns={[
                  { key: "qualified_name", header: isFa ? "نماد" : "Symbol", render: (row) => <span className="font-medium text-foreground">{row.qualified_name || row.name}</span> },
                  { key: "file_path", header: isFa ? "مسیر" : "File", render: (row) => <span dir="ltr" className="block truncate font-mono text-xs">{row.file_path}</span> },
                  { key: "lines", header: isFa ? "خطوط" : "Lines", render: (row) => `${row.start_line}–${row.end_line}`, narrowHide: true },
                ]}
                renderDetail={(row) => {
                  const id = String(row.id);
                  const snippet = snippetCache[id];
                  if (!row.file_path) {
                    return <p className="text-xs text-muted-foreground">{isFa ? "این گره مسیر فایل ندارد." : "This graph node has no source file path."}</p>;
                  }
                  if (snippet) {
                    return <pre dir="ltr" className="max-h-56 overflow-auto whitespace-pre-wrap break-words rounded border border-border-subtle bg-surface p-3 text-xs text-foreground">{snippet.content}</pre>;
                  }
                  return snippetLoadingId === id
                    ? <div className="flex items-center gap-2 text-xs text-muted-foreground"><Loader2 className="size-4 animate-spin" />{isFa ? "در حال بارگذاری قطعه کد..." : "Loading source snippet..."}</div>
                    : <p className="text-xs text-muted-foreground">{isFa ? "برای بارگذاری قطعه کد، ردیف را باز کنید." : "Expand this row to load its source snippet."}</p>;
                }}
                single
              />
            )}
          </section>
        ) : !searching ? (
          <EmptyPlaceholder
            icon={<Network className="size-5" />}
            title={isFa ? "منبعی برای نمایش انتخاب نشده است" : "No source results yet"}
            description={isFa ? "جستجو را برای یک منبع مشخص اجرا کنید تا فقط نتایج واقعی نمایش داده شوند." : "Run a search against a specific source to inspect returned records."}
          />
        ) : null}
      </main>

      <SearchCommand
        open={isCommandOpen}
        onOpenChange={setIsCommandOpen}
        sections={[]}
        hotkey={false}
        locale={isFa ? "fa" : "en"}
        onQuerySubmit={runDomainSearch}
        onQueryChange={(query) => {
          if (!query) {
            setSearchError(null);
            setSearchResults(null);
          }
        }}
        querySubmitLabel={searchLabel}
        isQuerySubmitting={searching}
        keepOpenOnQuerySubmit
        placeholder={isFa ? "جستجو در منبع انتخاب‌شده..." : "Search the selected source..."}
      >
        <div className="space-y-3">
          <SegmentedControl
            options={[
              { value: "kiwix", label: "Kiwix", icon: <BookOpen className="size-3.5" /> },
              { value: "nomad", label: "Nomad", icon: <Brain className="size-3.5" /> },
              { value: "codebase", label: isFa ? "قطعه کد" : "Codebase", icon: <Network className="size-3.5" /> },
            ]}
            value={searchSource}
            onChange={(value) => {
              setSearchSource(value as SearchSource);
              setSearchResults(null);
              setSearchError(null);
            }}
            aria-label={isFa ? "منبع جستجوی آفلاین" : "Offline source"}
            fullWidth
          />
          {searchError && <InlineAlert message={searchError} />}
        </div>
      </SearchCommand>
    </div>
  );
}
