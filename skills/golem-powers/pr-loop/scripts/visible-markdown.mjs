const EXCLUDED_BLOCK_MARKERS = new Map([
  ["<!-- Macroscope's pull request summary starts here -->", {
    end: "<!-- Macroscope's pull request summary ends here -->",
    name: 'Macroscope summary',
  }],
]);
const RAW_HTML = /<\/?[a-z][a-z0-9-]*(?=[\s/>]|$)|<\?|<![A-Z\[]/i;
const MACROSCOPE_FOOTER = /^ {0,3}>[ \t]*<sup><a href="https:\/\/app\.macroscope\.com">[^\r<>]*<\/a>[^\r<>]*<\/sup>[ \t]*$/;

// Keep the caller's prose rules intact. Only discard a complete generated footer.
export function withoutTrailingSummary(body) {
  const lines = body.split(/\r?\n/);
  const marker = line => line.replace(/^ {0,3}/, '').trimEnd();
  const start = lines.findIndex(line => EXCLUDED_BLOCK_MARKERS.has(marker(line)));
  if (start < 0) return body;
  const { end } = EXCLUDED_BLOCK_MARKERS.get(marker(lines[start]));
  const tail = lines.slice(start);
  const close = tail.findIndex(line => marker(line) === end);
  if (close < 0) throw Error('unclosed generated summary');
  if (tail.slice(close + 1).some(line => line.trim())) return body;
  visibleMarkdown(tail.join('\n'));
  return lines.slice(0, start).join('\n');
}

export function visibleMarkdown(markdown) {
  let fence = null;
  let comment = false;
  let rawHtml = null;
  let excludedBlock = null;
  const visible = [];
  for (const [index, line] of markdown.replace(/\r\n/g, '\n').split('\n').entries()) {
    if (rawHtml) {
      if (new RegExp(`</${rawHtml.tag}\\s*>`, 'i').test(line)) rawHtml = null;
      visible.push('');
      continue;
    }
    if (fence) {
      const close = line.match(/^ {0,3}(`{3,}|~{3,})[ \t]*$/);
      if (close && close[1][0] === fence[0] && close[1].length >= fence.length) fence = null;
      visible.push('');
      continue;
    }
    const marker = line.replace(/^ {0,3}/, '').trimEnd();
    if (excludedBlock && marker === excludedBlock.end) {
      excludedBlock = null;
      visible.push('');
      continue;
    }
    const block = comment || excludedBlock ? undefined : EXCLUDED_BLOCK_MARKERS.get(marker);
    if (block) {
      excludedBlock = { ...block, line: index + 1 };
      visible.push('');
      continue;
    }
    let clean = '';
    for (let i = 0; i < line.length;) {
      if (comment) {
        const end = line.indexOf('-->', i);
        if (end < 0) { clean += ' '.repeat(line.length - i); break; }
        clean += ' '.repeat(end + 3 - i);
        i = end + 3;
        comment = false;
      } else if (line.startsWith('<!--', i)) {
        comment = true;
        clean += '    ';
        i += 4;
      } else {
        clean += line[i++];
      }
    }
    if (excludedBlock) {
      // Reject constructs that can hide proof after the end marker. Check fence
      // delimiters even inside quoted or list content. The bot footer is inline.
      if (comment || /`{3,}|~{3,}/.test(clean) || (RAW_HTML.test(clean) && !MACROSCOPE_FOOTER.test(line))) {
        throw Error(`unsupported markup in ${excludedBlock.name} (PR body line ${index + 1})`);
      }
      visible.push('');
      continue;
    }
    const open = clean.match(/^ {0,3}(`{3,}|~{3,})/);
    if (open) { fence = open[1]; clean = ''; }
    const html = clean.match(/<(pre|textarea|script|style)(?=[\s/>]|$)/i);
    if (html) {
      rawHtml = { tag: html[1].toLowerCase(), line: index + 1 };
      if (new RegExp(`</${rawHtml.tag}\\s*>`, 'i').test(clean.slice(html.index + html[0].length))) rawHtml = null;
      clean = '';
    } else if (RAW_HTML.test(clean)) {
      // Conservatively reject other raw HTML instead of approximating block parsing.
      // This also excludes inline HTML/images; proof must use visible Markdown links.
      throw Error(`raw HTML is unsupported in visual proof (PR body line ${index + 1})`);
    }
    visible.push(clean);
  }
  if (rawHtml) throw Error(`unclosed raw HTML in visual proof (PR body line ${rawHtml.line})`);
  if (excludedBlock) throw Error(`unclosed ${excludedBlock.name} in visual proof (PR body line ${excludedBlock.line})`);
  if (comment || fence) throw Error('unclosed Markdown comment or fence');
  // Preserve character positions: removing excluded text must never create a heading/link.
  const prose = visible.join('\n');
  let result = '';
  for (let i = 0; i < prose.length;) {
    if (prose[i] !== '`') { result += prose[i++]; continue; }
    const opener = prose.slice(i).match(/^`+/)[0];
    let end = i + opener.length;
    while (end < prose.length) {
      if (prose[end] !== '`') { end++; continue; }
      const run = prose.slice(end).match(/^`+/)[0];
      if (run.length === opener.length) break;
      end += run.length;
    }
    if (end === prose.length) throw Error('unclosed Markdown code span');
    const after = end + opener.length;
    result += prose.slice(i, after).replace(/[^\n]/g, ' ');
    i = after;
  }
  return result;
}

export function isEscaped(text, index) {
  let backslashes = 0;
  while (index > 0 && text[--index] === '\\') backslashes++;
  return backslashes % 2 === 1;
}
