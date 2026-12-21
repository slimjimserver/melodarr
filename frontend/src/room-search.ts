/** Rooms can stream local choices while the catalog is still searching. */
export interface RoomTrack {
  title: string;
  artist: string;
  album?: string;
  artwork?: string;
  artworkFallback?: string;
}

export interface RoomChoice extends RoomTrack {
  id: string;
  state: string;
}

interface SearchBatch {
  phase: "plex" | "catalog";
  results: RoomChoice[];
  error?: string;
}

const streamMediaType = "application/x-ndjson";
export const searchMediaType = typeof TextDecoderStream === "undefined" ? "application/json" : streamMediaType;

function batch(value: Partial<SearchBatch>, expected?: SearchBatch["phase"]): SearchBatch {
  if (
    (expected && value?.phase !== expected)
    || !Array.isArray(value?.results)
    || !value.results.every(item =>
      typeof item?.id === "string" && item.id && typeof item.state === "string"
      && typeof item.title === "string" && typeof item.artist === "string")
    || (value.error !== undefined && typeof value.error !== "string")
  ) throw new Error("Invalid Room search result");
  return { phase: expected ?? "catalog", results: value.results, error: value.error };
}

export async function* readRoomSearch(response: Response): AsyncGenerator<SearchBatch> {
  // Older servers return one complete JSON result even with the new Accept header.
  if (response.headers.get("Content-Type")?.split(";")[0].trim() !== streamMediaType) {
    yield batch(await response.json());
    return;
  }
  if (!response.body) throw new Error("Missing Room search stream");

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  let expected: SearchBatch["phase"] | undefined = "plex";
  try {
    // A chunk may split a character or contain both records. Only parse complete lines.
    while (true) {
      const { done, value } = await reader.read();
      const lines = (pending + (value ?? "")).split("\n");
      if (!done) pending = lines.pop()!;
      for (const line of lines) {
        if (!line.trim()) continue;
        if (!expected) throw new Error("Unexpected Room search result");
        yield batch(JSON.parse(line), expected);
        expected = expected === "plex" ? "catalog" : undefined;
      }
      // Read through EOF so a successful fetch can finish normally.
      if (done) {
        if (expected) throw new Error("Incomplete Room search stream");
        return;
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}
