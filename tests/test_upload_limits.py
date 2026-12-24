import asyncio
import unittest

from fastapi import HTTPException

from auto_producer_api import read_upload_limited


class UploadLimitTests(unittest.TestCase):
    def test_upload_within_limit_is_returned(self):
        class Upload:
            async def read(self, size):
                self.requested_size = size
                return b"safe payload"

        upload = Upload()
        result = asyncio.run(read_upload_limited(upload, 32, "Test file"))
        self.assertEqual(result, b"safe payload")
        self.assertEqual(upload.requested_size, 33)

    def test_upload_over_limit_is_rejected_without_full_read(self):
        class Upload:
            async def read(self, size):
                self.requested_size = size
                return b"x" * size

        upload = Upload()
        with self.assertRaises(HTTPException) as context:
            asyncio.run(read_upload_limited(upload, 32, "Test file"))
        self.assertEqual(context.exception.status_code, 413)
        self.assertEqual(upload.requested_size, 33)

    def test_empty_upload_is_rejected(self):
        class Upload:
            async def read(self, size):
                return b""

        with self.assertRaises(HTTPException) as context:
            asyncio.run(read_upload_limited(Upload(), 32, "Test file"))
        self.assertEqual(context.exception.status_code, 413)


if __name__ == "__main__":
    unittest.main()
