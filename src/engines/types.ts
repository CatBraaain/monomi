export type EngineName = "google" | "duck" | "bing";

export interface SearchResult {
  rank: number;
  url: string;
  title?: string;
  snippet?: string;
}

export interface Engine {
  name: EngineName;
  buildSearchUrl(query: string): string;
  parseResults(html: string, pageUrl: string): SearchResult[];
}
