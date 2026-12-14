export interface NomadVaultStatus {
  qdrant: {
    status: string;
    points_count: number;
    collection: string;
  };
  kiwix: {
    status: string;
    books_count: number;
    books?: Array<{ id: string; title: string; url: string }>;
  };
  embedding_engine: {
    status: string;
    model: string;
  };
}

export interface NomadSearchResultItem {
  id: string;
  title: string;
  url?: string;
  snippet?: string;
  book?: string;
  score?: number;
  source: string;
  type: "document" | "vector";
}

export interface NomadSearchResponse {
  status: string;
  query: string;
  total_matches: number;
  vector_results: NomadSearchResultItem[];
  document_results: NomadSearchResultItem[];
}
