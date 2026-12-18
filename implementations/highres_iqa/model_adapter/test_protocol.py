"""Input validation regression tests; real model parity is tested separately."""
import io
import unittest

from PIL import Image

from server import RequestError, parse_upload


def image_bytes(size=(640, 480), format="PNG"):
    stream = io.BytesIO()
    Image.new("RGB", size, (20, 40, 60)).save(stream, format=format)
    return stream.getvalue()


def multipart(payload, name="image"):
    boundary = "highres-protocol-test"
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="../../bad.png"\r\n'
            'Content-Type: application/octet-stream\r\n\r\n').encode() + payload + f"\r\n--{boundary}--\r\n".encode()
    return f"multipart/form-data; boundary={boundary}", body


class UploadValidation(unittest.TestCase):
    def test_valid_bytes_preserved_and_actual_format_used(self):
        payload = image_bytes()
        raw, suffix, dimensions = parse_upload(*multipart(payload))
        self.assertEqual((raw, suffix, dimensions), (payload, ".png", (640, 480)))

    def test_invalid_image(self):
        with self.assertRaises(RequestError) as error:
            parse_upload(*multipart(b"bad image"))
        self.assertEqual(error.exception.status, 400)

    def test_wrong_field(self):
        with self.assertRaises(RequestError) as error:
            parse_upload(*multipart(image_bytes(), "other"))
        self.assertEqual(error.exception.status, 400)

    def test_short_side_limit(self):
        with self.assertRaises(RequestError) as error:
            parse_upload(*multipart(image_bytes((479, 480))))
        self.assertEqual(error.exception.status, 422)

    def test_unsupported_format(self):
        with self.assertRaises(RequestError) as error:
            parse_upload(*multipart(image_bytes(format="GIF")))
        self.assertEqual(error.exception.status, 415)

    def test_truncated_body(self):
        content_type, body = multipart(image_bytes())
        with self.assertRaises(RequestError) as error:
            parse_upload(content_type, body[:-40])
        self.assertEqual(error.exception.status, 400)

    def test_multiple_images(self):
        content_type, body = multipart(image_bytes())
        body = body.replace(b"--highres-protocol-test--\r\n", b"") + body
        with self.assertRaises(RequestError) as error:
            parse_upload(content_type, body)
        self.assertEqual(error.exception.status, 400)


if __name__ == "__main__":
    unittest.main()
