// Public read-only gateway. Uploads are possible only through the authenticated publisher.
const VERSION_RE = /^(\d+(?:\.\d+){1,3})(?:[_-](dev|alpha|beta|rc)(?:[._-]?(\d+))?)?$/;
const STAGE_RANK = {dev: 0, alpha: 1, beta: 2, rc: 3};

function parseVersionKey(value) {
  if (typeof value !== "string" || value.length > 64) return null;
  const match = VERSION_RE.exec(value);
  if (!match) return null;
  const parts = match[1].split(".").map(Number);
  while (parts.length < 4) parts.push(0);
  const stage = match[2] ? STAGE_RANK[match[2]] : 4;
  const tail = Number(match[3] || 0);
  return [...parts, stage, tail];
}

function compareVersionKeys(a, b) {
  for (let i = 0; i < 6; i++) {
    if (a[i] !== b[i]) return a[i] - b[i];
  }
  return 0;
}

async function parseManifestObject(object, platform) {
  if (!object) return {kind: "missing"};
  if (object.size > 65536) return {kind: "invalid"};
  const text = await object.text();
  try {
    const envelope = JSON.parse(text);
    if (envelope.state === "publishing") {
      if (envelope.product !== "RouterManager" || envelope.platform !== platform || envelope.channel !== "alpha")
        return {kind: "invalid"};
      return {kind: "publishing"};
    }
    const target = envelope.payload.platform || "win-x64";
    if (!manifestMatchesChannel(target, envelope.payload.variant, platform))
      return {kind: "invalid"};
    const version = envelope.payload.version;
    const key = parseVersionKey(version);
    if (!key) return {kind: "invalid"};
    return {kind: "manifest", text, version, key};
  } catch {
    return {kind: "invalid"};
  }
}

// Linux variants own separate channels; the signed payload platform stays
// linux-x64 (published clients verify it strictly) and the variant travels
// in the signed variant field. Legacy linux-x64 requests are Debian clients.
const LINUX_CHANNELS = {
  "linux-x64": "linux_debian-x64",
  "linux_debian-x64": "linux_debian-x64",
  "linux_mint-x64": "linux_mint-x64",
};
function manifestMatchesChannel(target, variant, channel) {
  // Variant must be absent (legacy Debian) or exactly one known string;
  // arrays/objects stringify into a matching channel name and are rejected.
  if (variant !== undefined && variant !== null && variant !== "" &&
      variant !== "linux_debian" && variant !== "linux_mint")
    return false;
  if (channel === "win-x64") return target === "win-x64" && !variant;
  if (target !== "linux-x64") return false;
  return (variant || "linux_debian") + "-x64" === channel;
}

// Pre-split Debian manifests live under channel/linux-x64/*.json. Until the
// first post-split Debian publication writes the new keys, fall back to the
// legacy keys so old deployments keep serving Debian updates; once a new
// key exists it always wins and the legacy key is never read again.
async function getChannelObject(env, platform, lane) {
  const key = platform === "win-x64"
    ? (lane === "alpha" ? "channel/manifest.json" : "channel/stable.json")
    : "channel/" + platform + "/" + lane + ".json";
  const object = await env.UPDATES.get(key);
  if (object || platform !== "linux_debian-x64") return object;
  return env.UPDATES.get("channel/linux-x64/" + lane + ".json");
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (!["GET", "HEAD"].includes(request.method))
      return new Response("Method not allowed", {status: 405, headers: {Allow: "GET, HEAD"}});
    if (url.pathname === "/health") {
      return Response.json({product: "RouterManager", service: "releases", schema: 1},
        {headers: {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}});
    }
    const offlineManifest = /^\/offline\/(openwrt-(?:common|capture))\/manifest$/.exec(url.pathname);
    if (offlineManifest) {
      const object = await env.UPDATES.get("channel/" + offlineManifest[1] + ".json");
      const headers = {"Cache-Control":"no-store", "X-Content-Type-Options":"nosniff", "Content-Type":"application/json; charset=utf-8"};
      if (!object) return new Response("Not found", {status:404, headers});
      if (object.size > 65536) return new Response("Invalid offline manifest", {status:503, headers});
      const body = await object.text();
      return new Response(request.method === "HEAD" ? null : body, {headers});
    }
    if (url.pathname === "/manifest") {
      const platforms=url.searchParams.getAll("platform");
      if(platforms.length>1 || [...url.searchParams.keys()].some(key=>key!=="platform"))
        return new Response("Invalid platform selector",{status:400});
      // No platform parameter is the legacy Windows request; an empty or
      // unknown value (including Object.prototype names such as
      // "constructor") is a client error, never the Windows manifest.
      const requested=platforms.length ? platforms[0] : "win-x64";
      if(requested!=="win-x64" && !Object.hasOwn(LINUX_CHANNELS, requested))
        return new Response("Unsupported platform",{status:400});
      const platform=requested==="win-x64" ? "win-x64" : LINUX_CHANNELS[requested];
      const code=request.headers.get("X-RouterManager-Test-Code") || "";
      if (code) {
        if (!/^[A-Za-z0-9_-]{6,96}$/.test(code)) return new Response("Invalid testing code",{status:403,headers:{"Cache-Control":"no-store"}});
        const digest=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(code));
        const hex=Array.from(new Uint8Array(digest),b=>b.toString(16).padStart(2,"0")).join("");
        if (code.length>96 || !env.TEST_CODE_SHA256 || hex!==env.TEST_CODE_SHA256)
          return new Response("Invalid testing code",{status:403,headers:{"Cache-Control":"no-store"}});
      }
      let object=null;
      if(platform==="win-x64" && request.headers.get("X-RouterManager-Update-Mode")!=="full-package")
        object=await env.UPDATES.get(code ? "channel/compat-win-x64-alpha.json" : "channel/compat-win-x64-stable.json");
      const headers={"Cache-Control":"no-store","Vary":"X-RouterManager-Test-Code, X-RouterManager-Update-Mode","X-Content-Type-Options":"nosniff"};
      if (!object && code) {
        const [alphaObj, stableObj] = await Promise.all([
          getChannelObject(env, platform, "alpha"),
          getChannelObject(env, platform, "stable"),
        ]);
        const [alpha, stable] = await Promise.all([
          parseManifestObject(alphaObj, platform),
          parseManifestObject(stableObj, platform),
        ]);
        if (alpha.kind === "publishing") {
          headers["Retry-After"] = "30";
          headers["X-RouterManager-Release-State"] = "publishing";
          return new Response(request.method === "HEAD" ? null : "Alpha publication in progress", {status: 503, headers});
        }
        if (alpha.kind === "invalid" || stable.kind === "invalid") {
          return new Response("Invalid manifest", {status: 503, headers});
        }
        let chosen = null;
        if (alpha.kind === "manifest" && stable.kind === "manifest") {
          chosen = compareVersionKeys(stable.key, alpha.key) >= 0 ? stable : alpha;
        } else if (alpha.kind === "manifest") {
          chosen = alpha;
        } else if (stable.kind === "manifest") {
          chosen = stable;
        }
        if (!chosen) return new Response(null, {status: 204, headers});
        headers["Content-Type"] = "application/json; charset=utf-8";
        return new Response(request.method === "HEAD" ? null : chosen.text, {status: 200, headers});
      }
      if(!object)object=await getChannelObject(env, platform, "stable");
      if (!object && !code) object=await getChannelObject(env, platform, "alpha");
      if (!object) return new Response(null,{status:204,headers});
      if (object.size>65536) return new Response("Invalid manifest",{status:503,headers});
      const text=await object.text();
      let version;
      try {
        const envelope=JSON.parse(text);
        if(envelope.state==="publishing") {
          if(envelope.product!=="RouterManager" || envelope.platform!==platform || envelope.channel!=="alpha")
            throw new Error("Invalid maintenance slot");
          if(!code)return new Response(null,{status:204,headers});
          headers["Retry-After"]="30";
          headers["X-RouterManager-Release-State"]="publishing";
          return new Response(request.method==="HEAD" ? null : "Alpha publication in progress",{status:503,headers});
        }
        const target=envelope.payload.platform || "win-x64";
        if(!manifestMatchesChannel(target,envelope.payload.variant,platform))
          throw new Error("Cross-platform manifest");
        version=envelope.payload.version;
      }catch {return new Response("Invalid manifest",{status:503,headers});}
      if (!code && !/^\d+(?:\.\d+){1,3}$/.test(version)) return new Response(null,{status:204,headers});
      headers["Content-Type"]="application/json; charset=utf-8";
      return new Response(request.method==="HEAD" ? null : text,{status:200,headers});
    }
    let key;
    if (/^\/offline\/openwrt-common\/files\/[a-f0-9]{64}\/RouterManager_OpenWrt_Common_Offline_[0-9A-Za-z_-]+\.zip$/.test(url.pathname))
      key = url.pathname.slice(1);
    else if (/^\/offline\/openwrt-capture\/files\/[a-f0-9]{64}\/RouterManager_OpenWrt_Capture_Offline_[0-9A-Za-z_-]+\.zip$/.test(url.pathname))
      key = url.pathname.slice(1);
    else if (/^\/offline\/openwrt-(?:common|capture)\/manifests\/[a-f0-9]{64}\.json$/.test(url.pathname))
      key = url.pathname.slice(1);
    else if (/^\/files\/(?:(?:win-x64|linux-x64|linux_debian-x64|linux_mint-x64)\/)?[a-f0-9]{64}\/(?:RouterManager|LuXiaoGuan)_v[0-9A-Za-z._-]+\.zip$/.test(url.pathname))
      key = url.pathname.slice(1);
    else if (/^\/(blobs\/[a-f0-9]{64}\.z|catalog\/[a-f0-9]{64}\.json)$/.test(url.pathname))
      key = url.pathname.slice(1);
    else return new Response("Not found", {status: 404});
    const isFile = key.startsWith("files/") || /^offline\/openwrt-(?:common|capture)\/files\//.test(key);
    const resumable = isFile || key.startsWith("blobs/");
    let ranged = false;
    let options = {};
    const range = resumable && request.method === "GET" && request.headers.get("Range");
    const match = range && /^bytes=(\d*)-(\d*)$/.exec(range);
    if (match && (match[1] || match[2])) {
      const info = await env.UPDATES.head(key);
      if (!info) return new Response("Not found", {status: 404});
      const ifRange = request.headers.get("If-Range");
      if (!ifRange || ifRange === info.httpEtag) {
        const first = match[1] ? Number(match[1]) : Math.max(0, info.size - Number(match[2]));
        const last = match[1] && match[2] ? Math.min(Number(match[2]), info.size - 1) : info.size - 1;
        if (!Number.isSafeInteger(first) || !Number.isSafeInteger(last) ||
            first > last || first >= info.size || (!match[1] && Number(match[2]) === 0))
          return new Response(null, {status: 416, headers: {"Content-Range": "bytes */" + info.size, "Accept-Ranges": "bytes"}});
        options = {range: {offset: first, length: last - first + 1}};
        ranged = true;
      }
    }
    const object = request.method === "HEAD"
      ? await env.UPDATES.head(key) : await env.UPDATES.get(key, options);
    if (!object) return new Response("Not found", {status: 404});
    const headers = new Headers();
    object.writeHttpMetadata(headers);
    headers.set("ETag", object.httpEtag);
    headers.set("X-Content-Type-Options", "nosniff");
    headers.set("Cache-Control", key !== "channel/manifest.json"
      ? "public, max-age=31536000, immutable" : "public, max-age=300");
    headers.set("Content-Type", isFile ? "application/zip" : key.startsWith("blobs/") ? "application/octet-stream" : "application/json; charset=utf-8");
    headers.set("Content-Length", String(ranged && object.range ? object.range.length : object.size));
    if (resumable) headers.set("Accept-Ranges", "bytes");
    if (isFile) {
      headers.set("Content-Disposition", 'attachment; filename="' + key.split("/").pop() + '"');
    }
    let status = 200;
    if (ranged && object.range) {
      const {offset, length} = object.range;
      headers.set("Content-Range", "bytes " + offset + "-" + (offset + length - 1) + "/" + object.size);
      status = 206;
    }
    return new Response(request.method === "HEAD" ? null : object.body, {status, headers});
  }
};
