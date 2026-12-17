import base64
import io
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

import agent_profiles


class AgentProfilesResumeTests(unittest.TestCase):
    def test_small_formatting_helpers(self):
        self.assertEqual("Rs 12,345", agent_profiles._money(12345))
        self.assertEqual("1st", agent_profiles._ordinal(1))
        self.assertEqual("2nd", agent_profiles._ordinal(2))
        self.assertEqual("11th", agent_profiles._ordinal(11))
        self.assertEqual("Company", agent_profiles._brand_short(""))
        self.assertEqual("Feat Systems", agent_profiles._brand_short("feat systems ai"))
        self.assertEqual("FSA", agent_profiles._brand_initials("feat systems ai"))
        self.assertEqual("FS", agent_profiles._brand_initials(""))

    def test_pdf_literal_and_pdf_text_extraction(self):
        self.assertEqual("Hello\n(World) A", agent_profiles._decode_pdf_literal(r"(Hello\n\(World\) \101)"))
        stream = b"BT (Python Developer) Tj [( FastAPI) 20 ( AWS)] TJ ET"
        compressed = zlib.compress(stream)
        pdf = b"%PDF-1.4\nstream\n" + compressed + b"\nendstream\n%%EOF"

        self.assertIn("Python Developer", agent_profiles._extract_pdf_text(pdf))

        raw_pdf = b"%PDF-1.4\nBT (Raw Text) Tj ET\n%%EOF"
        self.assertEqual("Raw Text", agent_profiles._extract_pdf_text(raw_pdf))

    def test_docx_and_encoded_resume_extraction(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "word/document.xml",
                "<w:document><w:p><w:t>Software Engineer</w:t></w:p><w:p><w:t>Python FastAPI</w:t></w:p></w:document>",
            )
            archive.writestr("word/header1.xml", "<w:p><w:t>Header Text</w:t></w:p>")
            archive.writestr("other.xml", "<w:t>Ignored</w:t>")
        docx_bytes = buffer.getvalue()

        text = agent_profiles._extract_docx_text(docx_bytes)
        self.assertIn("Software Engineer", text)
        self.assertIn("Header Text", text)

        encoded = "data:application/vnd.openxmlformats-officedocument.wordprocessingml.document;base64," + base64.b64encode(docx_bytes).decode()
        self.assertIn("Software Engineer", agent_profiles._extract_resume_text(encoded))

        plain_data_url = "data:text/plain,Python%20Developer%20with%205%20years"
        self.assertIn("Python Developer", agent_profiles._extract_resume_text(plain_data_url))

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "resume.txt"
            path.write_text("Backend Developer with 7 years Python", encoding="utf-8")
            self.assertIn("Backend Developer", agent_profiles._extract_resume_text(str(path)))

    def test_text_resume_digest_skills_experience_and_role(self):
        text = """
        Resume
        Software Engineer
        Python FastAPI AWS Docker
        linkedin.com/in/example
        Experience
        Software Engineer
        7 years
        """

        digest = agent_profiles._build_resume_digest(text)
        self.assertIn("Software Engineer", digest)
        self.assertNotIn("linkedin.com", digest)
        self.assertEqual("python, fastapi, aws, docker", agent_profiles._extract_resume_skills(text, limit=4))
        self.assertEqual("around 7 years of experience", agent_profiles._detect_years_experience(text))
        self.assertEqual("Software Engineer", agent_profiles._infer_role_from_resume(text))
        self.assertEqual("", agent_profiles._extract_resume_skills("no matching keywords"))
        self.assertEqual("", agent_profiles._detect_years_experience(""))
        self.assertEqual("", agent_profiles._infer_role_from_resume(""))

    def test_resume_text_base64_and_invalid_inputs(self):
        plain = base64.b64encode(b"Customer Support resume with operations and testing experience").decode()
        padded = plain + ("A" * 260)
        self.assertIn("Customer Support", agent_profiles._extract_resume_text(padded))
        self.assertEqual("", agent_profiles._extract_resume_text(""))
        self.assertEqual("", agent_profiles._extract_resume_text("data:text/plain;base64,%%%"))
        self.assertEqual("short raw text", agent_profiles._extract_resume_text("short raw text"))
