#!/usr/bin/env node
// Read a public post without forwarding the user's share parameters or cookies.
import { execFileSync } from "node:child_process";

function postId(input) {
  if (/^[1-9]\d{0,19}$/.test(input)) return input;
  const url = new URL(input);
  const match = url.pathname.match(
    /^\/(?:\w{1,15}|i\/web)\/status(?:es)?\/([1-9]\d{0,19})(?:\/(?:photo|video)\/\d+)?\/?$/i
  );
  if (!/^https?:$/.test(url.protocol) ||
      !/^(?:(?:www|mobile|m)\.)?(?:x|twitter)\.com$/i.test(url.hostname) ||
      url.username || url.password || !match) {
    throw new Error("请提供 X 或 Twitter 帖子链接或纯数字帖子 ID");
  }
  return match[1];
}

function summarize(post) {
  const handle = post.author?.screen_name;
  const article = post.article;
  const media = post.media?.all ?? [
    ...(post.media?.photos ?? []), ...(post.media?.videos ?? [])
  ];
  return {
    url: "https://x.com/" + (handle || "i") + "/status/" + post.id,
    author: handle,
    posted: post.created_at,
    text: post.text,
    article: article && {
      title: article.title,
      text: article.content?.blocks?.map(block => block.text).join("\n") || article.preview_text
    },
    replyTo: post.replying_to_status && "https://x.com/i/status/" + post.replying_to_status,
    links: post.raw_text?.facets?.filter(item => item.type === "url").map(item => item.replacement),
    media: media.map(item => ({
      type: item.type,
      url: item.url,
      alt: item.altText ?? item.alt_text,
      thumbnail: item.thumbnail_url,
      seconds: item.duration,
      preview: item.formats?.find(format => format.container === "mp4" && format.width >= 640)?.url
    }))
  };
}

function fetchPost(id, retry = false) {
  const route = retry ? "i/status/" : "status/";
  const json = execFileSync(process.platform === "win32" ? "curl.exe" : "curl", [
    "-q", ...(retry ? [] : ["--ipv4"]), "--compressed", "--silent", "--show-error",
    "--fail", "--max-time", "12", "--connect-timeout", "6", "https://api.fxtwitter.com/" + route + id
  ], { encoding: "utf8", maxBuffer: 4 * 1024 * 1024, timeout: 15000, stdio: "pipe" });
  const { tweet } = JSON.parse(json);
  if (!tweet || String(tweet.id) !== id) throw new Error("无法确认返回的帖子 ID");
  return tweet;
}

function readPublicPost(id) {
  try {
    return fetchPost(id);
  } catch (error) {
    // Retry interrupted transfers once, from scratch, allowing either IP family.
    if (![6, 7, 18, 28, 52, 56].includes(error.status)) throw error;
    return fetchPost(id, true);
  }
}

try {
  const tweet = readPublicPost(postId(process.argv[2] || ""));
  const result = summarize(tweet);
  if (tweet.quote?.id) result.quote = summarize(tweet.quote);
  console.log(JSON.stringify(result, null, 2));
} catch (error) {
  console.error("读取公开帖失败。", error.message);
  process.exitCode = 1;
}
