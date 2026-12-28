"""Test helper: one old.reddit post page, in the shapes seen on real pages.

The markup is cut from saved pages and trimmed to what the parser reads. Every
post id, media id, signature, title and name is made up. Not a test module (the
name doesn't match test*.py).

The collapsed gallery form is as saved. No page with the inline form was saved,
so inline_expando is the same markup placed in the page unescaped.
"""
from html import escape

POST = "abc123"


def preview_url(media_id, ext=".jpg", width=600):
    return f"https://preview.redd.it/{media_id}{ext}?width={width}&format=pjpg&auto=webp&s=SIG"


def tile(media_id, ext=".jpg", post_id=POST):
    src = f"https://preview.redd.it/{media_id}{ext}?width=108&crop=smart&auto=webp&s=SIG"
    return (
        f' <div class="gallery-tile gallery-navigation" id="media-tile-{post_id}-{media_id}" '
        f'data-action="preview" data-id36="{post_id}" data-media-id="{media_id}" '
        f'style="max-width: 108px ; float: left ; padding: 4px"> '
        f'<div class="media-preview-content gallery-tile-content"> '
        f'<img class="preview" src="{escape(src)}" width="108" height="144"> </div> </div>')


def gallery_markup(tiles, media_ids, post_id=POST):
    return (
        f' <div class="media-preview" data-media-ids="{",".join(media_ids)}" '
        f'id="media-preview-{post_id}" style=""> <div class="media-gallery"> '
        f'<div class="gallery-tiles">{"".join(tiles)} </div> </div> </div> ')


def collapsed_expando(markup):
    return ('<div class="expando expando-uninitialized" style=\'display: none\' '
            f'data-cachedhtml="{escape(markup)}" data-pin-condition="function() '
            '{return this.style.display != \'none\';}" ><span class="error">loading...</span></div>')


def inline_expando(markup):
    return f'<div class="expando">{markup}</div>'


def image_link(url, text=None):
    return f'<p><a href="{escape(url)}">{escape(url if text is None else text)}</a></p>'


def _usertext(body):
    return ('<form action="#" class="usertext warn-on-unload"><div class="usertext-body '
            f'may-blank-within md-container " ><div class="md">{body}</div>\n</div></form>')


def text_expando(body):
    return f'<div class="expando expando-uninitialized" >{_usertext(body)}</div>'


def post_page(expando="", *, comments="", url=None, domain="old.reddit.com",
              post_id=POST, unclosed_div=False):
    gallery = url is None
    url = url or f"https://www.reddit.com/gallery/{post_id}"
    return (
        '<html><head><title>A title : SomeSub</title></head><body><div class="content" role="main">'
        '<div id="siteTable" class="sitetable linklisting">'
        f'<div class=" thing id-t3_{post_id} odd&#32; saved link " id="thing_t3_{post_id}" '
        f'data-fullname="t3_{post_id}" data-type="link" data-is-gallery="{str(gallery).lower()}" '
        f'data-subreddit="SomeSub" data-url="{escape(url)}" data-domain="{domain}" >'
        '<p class="parent"></p><div class="entry unvoted"><div class="top-matter">'
        f'<p class="title"><a class="title" href="{escape(url)}">A title</a></p></div>{expando}'
        f'{"<div>" if unclosed_div else ""}</div><div class="child" ></div></div></div>'
        '<div class="commentarea"><div class="sitetable nestedlisting">'
        '<div class=" thing id-t1_ccc comment " data-fullname="t1_ccc" data-type="comment">'
        f'<div class="entry unvoted">{_usertext(comments)}</div></div></div></div></div></body></html>')


def text_post(body="", **kw):
    return post_page(text_expando(body), url=f"/r/SomeSub/comments/{POST}/a_title/",
                     domain="self.SomeSub", **kw)


def collapsed_gallery(media_ids=("img1", "img2"), **kw):
    return post_page(collapsed_expando(
        gallery_markup([tile(m) for m in media_ids], media_ids)), **kw)
