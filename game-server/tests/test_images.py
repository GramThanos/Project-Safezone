"""Tests for the reward icon fetch: what it will fetch and what it will accept.

The fetch runs in the one container that reaches both the internet and the
internal network, for an admin-authored URL, so the rules that keep it pointed
outward - https, public addresses, an image by its own bytes - are what is
tested. DNS is injected; nothing here touches the network.
"""
import os
import socket
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
import images  # noqa: E402


def resolver(*addresses):
    def resolve(host, port, proto=None):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (a, port)) for a in addresses]
    return resolve


def failing_resolver(host, port, proto=None):
    raise socket.gaierror('no such host')


class TestSniff(unittest.TestCase):
    def test_image_types(self):
        self.assertEqual(images.sniff(b'\x89PNG\r\n\x1a\n....'), 'image/png')
        self.assertEqual(images.sniff(b'\xff\xd8\xff\xe0....'), 'image/jpeg')
        self.assertEqual(images.sniff(b'GIF89a....'), 'image/gif')
        self.assertEqual(images.sniff(b'RIFF\x00\x00\x00\x00WEBPVP8 '), 'image/webp')

    def test_not_images(self):
        # SVG is a document that can carry script, served from our own origin.
        self.assertIsNone(images.sniff(b'<svg xmlns="http://www.w3.org/2000/svg"/>'))
        self.assertIsNone(images.sniff(b'<!DOCTYPE html><html>'))
        self.assertIsNone(images.sniff(b'RIFF\x00\x00\x00\x00WAVE'))
        self.assertIsNone(images.sniff(b''))
        self.assertIsNone(images.sniff(None))


class TestCheckUrl(unittest.TestCase):
    def test_public_https_is_allowed(self):
        self.assertIsNone(images.check_url('https://pzwiki.net/w/images/f/fb/Axe.png',
                                           resolve=resolver('104.21.10.10')))

    def test_https_only(self):
        for url in ('http://pzwiki.net/a.png', 'ftp://pzwiki.net/a.png',
                    'file:///etc/passwd', 'gopher://x/', ''):
            self.assertIsNotNone(images.check_url(url, resolve=resolver('104.21.10.10')), url)

    def test_internal_addresses_are_refused(self):
        for address in ('127.0.0.1', '10.0.0.5', '172.18.0.3', '192.168.1.1',
                        '169.254.169.254', '0.0.0.0', '::1', 'fd00::1', '::ffff:10.0.0.1'):
            self.assertIsNotNone(
                images.check_url('https://example.com/a.png', resolve=resolver(address)), address)

    def test_one_internal_answer_among_public_ones_is_refused(self):
        self.assertIsNotNone(images.check_url(
            'https://example.com/a.png', resolve=resolver('104.21.10.10', '10.0.0.5')))

    def test_literal_internal_ip_is_refused(self):
        self.assertIsNotNone(images.check_url('https://127.0.0.1/a.png'))
        self.assertIsNotNone(images.check_url('https://[::1]/a.png'))

    def test_unresolvable_and_malformed(self):
        self.assertIsNotNone(images.check_url('https://nope.invalid/a.png', resolve=failing_resolver))
        self.assertIsNotNone(images.check_url('https://user:pw@example.com/a.png',
                                              resolve=resolver('104.21.10.10')))
        self.assertIsNotNone(images.check_url('https:///a.png', resolve=resolver('104.21.10.10')))

    def test_fetch_refuses_before_connecting(self):
        result, error = images.fetch('http://backend:5000/api/admin/users')
        self.assertIsNone(result)
        self.assertIn('https', error)


if __name__ == '__main__':
    unittest.main()
