import json, os, re, time, urllib.request

GRAPHQL_URL = "https://api.github.com/graphql"
OUT_DIR = "data"
CHUNKS_DIR = os.path.join(OUT_DIR, "chunks")
SEARCH_DIR = os.path.join(OUT_DIR, "search")
STATE_FILE = os.path.join(OUT_DIR, "state.json")
CACHE_FILE = os.path.join(OUT_DIR, "apps_cache.json")
MANIFEST_FILE = os.path.join(OUT_DIR, "manifest.json")

CHUNK_SIZE = 100
MAX_REQUESTS = 180

QUERIES = [
    f"{base} {stars} sort:stars-desc"
    for base in ("topic:android", "topic:android-app", "topic:fdroid", "topic:apk")
    for stars in (
        "stars:>5000", "stars:2000..5000", "stars:1000..1999",
        "stars:500..999", "stars:250..499", "stars:100..249",
        "stars:50..99", "stars:20..49", "stars:5..19", "stars:2..4"
    )
]

GQL = """
query($q: String!, $cursor: String) {
  search(query: $q, type: REPOSITORY, first: 50, after: $cursor) {
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on Repository {
        nameWithOwner name url createdAt updatedAt stargazerCount
        owner { login avatarUrl }
        repositoryTopics(first: 4) { nodes { topic { name } } }
        releases(first: 3, orderBy: {field: CREATED_AT, direction: DESC}) {
          nodes {
            tagName publishedAt isPrerelease
            releaseAssets(first: 15) {
              nodes { name downloadUrl size }
            }
          }
        }
      }
    }
  }
}
"""

def fmt_size(b, lang="ar"):
    b = int(b or 0)
    if b <= 0: return "—"
    mb = b / (1024 * 1024)
    if mb >= 1:
        v = round(mb, 1)
        return f"{v} MB" if lang == "en" else f"{v} م.ب"
    kb = max(1, round(b / 1024))
    return f"{kb} KB" if lang == "en" else f"{kb} ك.ب"

def run_graphql(token, q, cursor=None, retries=3):
    payload = json.dumps({"query": GQL, "variables": {"q": q, "cursor": cursor}}).encode("utf-8")
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                GRAPHQL_URL, data=payload, method="POST",
                headers={"Content-Type": "application/json", "User-Agent": "SivanStoreIndexer/2.0", "Authorization": f"Bearer {token}"}
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            if attempt == retries - 1: raise
            time.sleep(3 * (attempt + 1))

def pick_best_apk(releases):
    def score_asset(a):
        n = (a.get("name") or "").lower()
        if not n.endswith(".apk") or not a.get("downloadUrl"):
            return -1
        s = 10
        if "universal" in n or "arm64" in n: s += 3
        if "release" in n: s += 2
        if "debug" in n or "unsigned" in n: s -= 5
        return s

    for include_pre in (False, True):
        for rel in releases or []:
            if not include_pre and rel.get("isPrerelease"):
                continue
            apks = [(score_asset(a), a) for a in (rel.get("releaseAssets") or {}).get("nodes") or []]
            apks = [x for x in apks if x[0] >= 0]
            if apks:
                apks.sort(key=lambda x: x[0], reverse=True)
                return rel, apks[0][1]
    return None, None

def main():
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise RuntimeError("GITHUB_TOKEN is missing")

    os.makedirs(CHUNKS_DIR, exist_ok=True)
    os.makedirs(SEARCH_DIR, exist_ok=True)

    state = {"qIdx": 0, "cursor": None, "done": False}
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
    if state.get("done"):
        print("All queries completed.")
        return

    all_apps = {}
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            for item in json.load(f):
                all_apps[item["id"]] = item

    reqs = 0
    while state["qIdx"] < len(QUERIES) and reqs < MAX_REQUESTS:
        q = QUERIES[state["qIdx"]]
        try:
            res = run_graphql(token, q, state.get("cursor"))
        except Exception as e:
            print(f"Paused safely on error: {e}")
            break
        reqs += 1
        sdata = (res.get("data") or {}).get("search")
        if not sdata:
            print("Rate limit or API notice:", res.get("errors"))
            break

        for repo in sdata.get("nodes") or []:
            if not repo: continue
            rel, asset = pick_best_apk((repo.get("releases") or {}).get("nodes"))
            if not asset: continue
            full_name = repo["nameWithOwner"]
            app_id = f"gh__{full_name.replace('/', '_')}"
            sz = int(asset.get("size") or 0)
            topics = [t["topic"]["name"] for t in ((repo.get("repositoryTopics") or {}).get("nodes") or []) if t.get("topic")]
            all_apps[app_id] = {
                "id": app_id,
                "name": repo["name"], "nameEn": repo["name"],
                "dev": (repo.get("owner") or {}).get("login") or "GitHub",
                "devEn": (repo.get("owner") or {}).get("login") or "GitHub",
                "store": "GitHub Releases", "storeEn": "GitHub Releases",
                "size": fmt_size(sz, "ar"), "sizeEn": fmt_size(sz, "en"),
                "sizeMB": round(max(0.1, sz / (1024 * 1024)), 1) if sz else 10,
                "created": (repo.get("createdAt") or "2024-01-01")[:10],
                "updated": (rel.get("publishedAt") or repo.get("updatedAt") or "2024-01-01")[:10],
                "version": rel.get("tagName") or "1.0",
                "pkg": full_name,
                "cats": topics[:4],
                "iconUrl": (repo.get("owner") or {}).get("avatarUrl"),
                "shotUrls": [],
                "apkUrl": asset["downloadUrl"],
                "dlCount": int(repo.get("stargazerCount") or 0) * 20,
            }

        pinfo = sdata.get("pageInfo") or {}
        if pinfo.get("hasNextPage") and pinfo.get("endCursor"):
            state["cursor"] = pinfo["endCursor"]
        else:
            state["qIdx"] += 1
            state["cursor"] = None
        time.sleep(0.4)

    if state["qIdx"] >= len(QUERIES):
        state["done"] = True

    apps_list = list(all_apps.values())
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(apps_list, f, ensure_ascii=False, separators=(",", ":"))
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

    chunk_files = []
    for i in range(0, len(apps_list), CHUNK_SIZE):
        cname = f"chunk-{len(chunk_files)+1:05d}.json"
        with open(os.path.join(CHUNKS_DIR, cname), "w", encoding="utf-8") as f:
            json.dump(apps_list[i:i+CHUNK_SIZE], f, ensure_ascii=False, separators=(",", ":"))
        chunk_files.append(f"chunks/{cname}")

    shards = {}
    for app in apps_list:
        clean = re.sub(r"[^a-z0-9_-]", "_", app["nameEn"].lower())
        tok = clean[:2] if len(clean) >= 2 else (clean[0] if clean else "_")
        arr = shards.setdefault(tok, [])
        if len(arr) < 200: arr.append(app)
    for tok, items in shards.items():
        with open(os.path.join(SEARCH_DIR, f"{tok}.json"), "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, separators=(",", ":"))

    with open(MANIFEST_FILE, "w", encoding="utf-8") as f:
        json.dump({
            "totalApps": len(apps_list),
            "chunkSize": CHUNK_SIZE,
            "chunks": chunk_files,
            "searchDir": "search/",
            "searchPrefixLen": 2,
            "hasMore": not state["done"],
        }, f, ensure_ascii=False, indent=2)

    print(f"Saved {len(apps_list)} GitHub APK apps in {len(chunk_files)} chunks.")

if __name__ == "__main__":
    main()
