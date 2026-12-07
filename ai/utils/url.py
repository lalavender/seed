"""URL 规范化与 OAuth 浏览器页面."""

import html
from typing import NotRequired, TypedDict


def normalize_http_url(value: str) -> str:
    """补全缺失的 https scheme 并去掉末尾斜杠."""
    with_scheme = (
        value if value.startswith(("http://", "https://")) else f"https://{value}"
    )
    return with_scheme.rstrip("/")


LOGO_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 800" aria-hidden="true">'
    '<path fill="#F09082" d="M165.29 165.29H517.36V400H400V282.65H165.29Z"/>'
    '<path fill="#4D9ABF" d="M165.29 282.65H282.65V400H400V517.36H282.65V634.72H165.29Z"/>'
    '<path fill="#F1BE58" d="M517.36 400H634.72V634.72H517.36Z"/></svg>'
)

_PAGE_STYLE = """    :root {
      --text: #fafafa;
      --text-dim: #a1a1aa;
      --page-bg: #09090b;
      --font-sans: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, "Noto Sans", sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol", "Noto Color Emoji";
      --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;
    }
    * { box-sizing: border-box; }
    html { color-scheme: dark; }
    body {
      margin: 0;
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 24px;
      background: var(--page-bg);
      color: var(--text);
      font-family: var(--font-sans);
      text-align: center;
    }
    main {
      width: 100%;
      max-width: 560px;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
    }
    .logo {
      width: 72px;
      height: 72px;
      display: block;
      margin-bottom: 24px;
    }
    h1 {
      margin: 0 0 10px;
      font-size: 28px;
      line-height: 1.15;
      font-weight: 650;
      color: var(--text);
    }
    p {
      margin: 0;
      line-height: 1.7;
      color: var(--text-dim);
      font-size: 15px;
    }
    .details {
      margin-top: 16px;
      font-family: var(--font-mono);
      font-size: 13px;
      color: var(--text-dim);
      white-space: pre-wrap;
      word-break: break-word;
    }"""


class PageOptions(TypedDict):  # noqa: D101 - TypedDict 及子类，字段名即文档
    title: str
    heading: str
    message: str
    details: NotRequired[str]


def _render_page(options: PageOptions) -> str:
    title = html.escape(options["title"])
    heading = html.escape(options["heading"])
    message = html.escape(options["message"])
    details = (
        html.escape(details_value)
        if (details_value := options.get("details"))
        else None
    )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{title}</title>
  <style>
{_PAGE_STYLE}
  </style>
</head>
<body>
  <main>
    <div class="logo">{LOGO_SVG}</div>
    <h1>{heading}</h1>
    <p>{message}</p>
    {f'<div class="details">{details}</div>' if details else ""}
  </main>
</body>
</html>"""


def oauth_success_html(message: str) -> str:
    return _render_page(
        {
            "title": "Authentication successful",
            "heading": "Authentication successful",
            "message": message,
        }
    )


def oauth_error_html(message: str, details: str | None = None) -> str:
    options: PageOptions = {
        "title": "Authentication failed",
        "heading": "Authentication failed",
        "message": message,
    }
    if details:
        options["details"] = details
    return _render_page(options)
