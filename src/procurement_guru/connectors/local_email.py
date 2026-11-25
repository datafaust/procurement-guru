"""Bounded, offline RFC 5322 decoding; no mailbox, network or attachment access."""
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
from pathlib import Path

from procurement_guru.connectors.base import ConnectorError

MAX_EMAIL_BYTES = 2 * 1024 * 1024
MAX_EMAIL_FILES = 200


class TextHTML(HTMLParser):
    """Keep structural boundaries and link targets, never load remote content."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style', 'head'}:
            self.hidden += 1
        if not self.hidden:
            if tag in {'br', 'p', 'div', 'tr', 'li', 'h1', 'h2', 'h3'}:
                self.parts.append('\n')
            if tag == 'a':
                self.links.append(dict(attrs).get('href', ''))

    def handle_endtag(self, tag):
        if tag in {'script', 'style', 'head'}:
            self.hidden = max(0, self.hidden - 1)
        elif not self.hidden:
            if tag == 'a' and self.links:
                self.parts.append(' ' + self.links.pop() + ' ')
            if tag in {'p', 'div', 'tr', 'li', 'h1', 'h2', 'h3'}:
                self.parts.append('\n')
            elif tag in {'td', 'th'}:
                self.parts.append(' ')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def decode_email(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError('Email must be a regular file, not a symbolic link')
    with path.open('rb') as stream:
        raw = stream.read(MAX_EMAIL_BYTES + 1)
    if len(raw) > MAX_EMAIL_BYTES:
        raise ValueError('Email exceeds 2 MiB')
    message = BytesParser(policy=policy.default).parsebytes(raw)
    body = message.get_body(preferencelist=('plain', 'html'))
    if body is None or body.get_content_disposition() == 'attachment':
        raise ValueError('Email has no supported text body')
    text = body.get_content()
    if body.get_content_type() == 'text/html':
        parser = TextHTML()
        parser.feed(text)
        text = ''.join(parser.parts)
    try:
        sent = parsedate_to_datetime(str(message.get('Date', '')))
        sent_at = sent.isoformat() if sent.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        sent_at = None
    # Never persist From/To, recipient names, subject, attachments or raw headers.
    return {'text': text, 'email_sha256': hashlib.sha256(raw).hexdigest(),
            'email_sent_at': sent_at}


def email_paths(path):
    if not path:
        raise ConnectorError('Configure [nyscr].inbox_dir or pass --eml PATH; no mailbox access is provided')
    root = Path(path).expanduser()
    if root.is_symlink():
        raise ConnectorError('Email input must not be a symbolic link')
    if root.is_file():
        if root.suffix.lower() != '.eml':
            raise ConnectorError('Email input must be an .eml file')
        return [root]
    if not root.is_dir():
        raise ConnectorError('Configured email input is missing or not a directory')
    paths = []
    for child in root.iterdir():
        if child.suffix.lower() == '.eml':
            paths.append(child)
            if len(paths) > MAX_EMAIL_FILES:
                raise ConnectorError('Inbox exceeds 200 .eml files; select a smaller local batch')
    if not paths:
        raise ConnectorError('No .eml files found in configured inbox')
    return sorted(paths)
