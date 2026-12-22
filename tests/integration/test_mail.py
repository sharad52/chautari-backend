"""SmtpMailer against a real Mailpit container."""

from collections.abc import Iterator

import httpx
import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import HttpWaitStrategy

from app.core.mail import EmailMessage, SmtpMailer
from tests.helpers import make_settings

MAILPIT_IMAGE = "axllent/mailpit:v1.35.1"


@pytest.fixture(scope="module")
def mailpit() -> Iterator[DockerContainer]:
    container = (
        DockerContainer(MAILPIT_IMAGE)
        .with_exposed_ports(1025, 8025)
        .waiting_for(HttpWaitStrategy(8025, "/livez").for_status_code(200))
    )
    with container:
        yield container


async def test_smtp_mailer_delivers_to_mailpit(mailpit: DockerContainer) -> None:
    host = mailpit.get_container_host_ip()
    settings = make_settings(
        smtp_host=host,
        smtp_port=int(mailpit.get_exposed_port(1025)),
        smtp_security="none",
        mail_from="Chautari <no-reply@example.com>",
    )
    await SmtpMailer(settings).send(
        EmailMessage(to="asha@example.com", subject="Verify your email", text="Hello")
    )
    api = f"http://{host}:{mailpit.get_exposed_port(8025)}/api/v1/messages"
    async with httpx.AsyncClient() as client:
        body = (await client.get(api)).json()
    assert body["total"] == 1
    message = body["messages"][0]
    assert message["Subject"] == "Verify your email"
    assert message["To"][0]["Address"] == "asha@example.com"
    assert message["From"]["Address"] == "no-reply@example.com"
