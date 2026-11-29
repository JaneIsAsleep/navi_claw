"""Read the complete announcement list; missing markup differs from an empty list."""
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, urljoin, urlparse


class _Node:
    def __init__(self, tag="", attrs=()):
        self.tag, self.attrs, self.children = tag, dict(attrs), []

    def find(self, *, identity=None, class_name=None, tag=None):
        for child in self.children:
            if not isinstance(child, _Node):
                continue
            if ((identity is None or child.attrs.get("id") == identity)
                    and (class_name is None or class_name in child.attrs.get("class", "").split())
                    and (tag is None or child.tag == tag)):
                yield child
            yield from child.find(identity=identity, class_name=class_name, tag=tag)

    def text(self):
        if self.tag in {"script", "style"}:
            return ""
        content = "".join(child.text() if isinstance(child, _Node) else child for child in self.children)
        return content + ("\n" if self.tag in {"p", "div", "li", "br", "h3", "tr"} else "")


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node()
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse_announcements(html, source_url):
    tree = _Tree()
    tree.feed(html)
    container = next(tree.root.find(identity="announcementList"), None)
    if container is None:
        raise ValueError("Blackboard 公告结构未能识别")
    items = []
    for node in container.find(tag="li", class_name="clearfix"):
        def content(class_name):
            found = next(node.find(class_name=class_name), None)
            return found.text().strip() if found else ""

        links, course_ids = [], set()
        for link in node.find(tag="a"):
            url = urljoin(source_url, link.attrs.get("href") or "")
            parsed = urlparse(url)
            if parsed.scheme != "https" or parsed.hostname != "bb.sustech.edu.cn":
                continue
            course_ids.update(parse_qs(parsed.query).get("course_id", []))
            label = " ".join(link.text().split())
            if label:
                links.append({"text": label, "href": url})
        identity = node.attrs.get("id") or ""
        items.append({
            "id": identity, "title": content("item"), "info": content("announcementInfo"),
            "details": content("details"), "attachments": links,
            "course_id": next(iter(course_ids)) if len(course_ids) == 1 else "",
            "url": source_url + ("#" + quote(identity, safe="_-") if identity else ""),
        })
    return items
