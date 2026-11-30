"""/ping (UptimeRobot): responde sem tocar no banco, para o servidor não dormir sem acordar a Neon."""
from sqlalchemy import event

from erp.models import db
from tests.test_almox import BaseAlmox


class TestPing(BaseAlmox):
    def test_ping_sem_banco(self):
        consultas = []
        with self.app.app_context():
            motor = db.engine
        ouvir = lambda *a, **k: consultas.append(a[2])  # noqa: E731
        event.listen(motor, "before_cursor_execute", ouvir)
        try:
            c = self.app.test_client()
            r = c.get("/ping")
            h = c.head("/ping")
        finally:
            event.remove(motor, "before_cursor_execute", ouvir)
        self.assertEqual((r.status_code, r.get_data(as_text=True), h.status_code), (200, "ok", 200))
        self.assertEqual(consultas, [])
        self.assertEqual(r.headers["Cache-Control"], "no-store")
