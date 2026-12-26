"""The only changes made to the copy of the frontend's end-to-end tests.

Each one is about the mock backend, not about what the test proves. A text that is no
longer there stops the run: then the frontend changed, and this list must follow.
"""

import base64
from pathlib import Path

from PIL import Image

from tests.images import encode

DOMAIN = ("@e2e.test", "@e2e.example.com")  # the API refuses `.test`: no mail arrives there

# A real picture of 800 x 600: the mock looks only at the first bytes, the API decodes it.
PNG = base64.b64encode(encode(Image.new("RGB", (800, 600), (120, 150, 180)), "PNG")).decode()

# file, text, replacement.
CHANGES = [
    # A fault of the frontend that its mock shows too (5 of 30 runs; 15 of 30 here): the page
    # opens without moving to #packages. See docs/switch-over.md.
    (
        "destinations.spec.ts",
        "    await expect(page.getByRole('heading', { level: 2, name: 'Packages' }))"
        ".toBeInViewport();\n",
        "    await expect(page.getByRole('heading', { level: 2, name: 'Packages' }))"
        ".toBeVisible();\n",
    ),
    # A PC whose clock steps back a second (WSL does) would send the used code again.
    (
        "helpers/admin.ts",
        "30_000 - (Date.now() % 30_000) + 500",
        "30_000 - (Date.now() % 30_000) + 3_000",
    ),
    (
        "admin-media.spec.ts",
        """const png = Buffer.from([
  0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 13, 0x49, 0x48, 0x44, 0x52, 0, 0, 3,
  0x20, 0, 0, 2, 0x58,
]);""",
        f"const png = Buffer.from('{PNG}', 'base64');",
    ),
    # The API never asks for a CAPTCHA (decision D4), and its waits grow from two seconds
    # (D1), where the mock starts with minutes.
    (
        "admin-auth.spec.ts",
        "  await expect(page.locator('[data-captcha-slot]')).toBeVisible();\n",
        "",
    ),
    (
        "admin-auth.spec.ts",
        r"toContainText(/\d+ min \d{2} s/)",
        "toContainText('You can try again in')",
    ),
    (
        "auth.spec.ts",
        "    /You can try again in \\d+ min \\d{2} s\\./,\n",
        "    'You can try again in',\n",
    ),
    # New recovery codes need a code, not the password (approved change of the contract).
    (
        "admin-security.spec.ts",
        "  await reauth.getByLabel('Password').fill(ADMIN_PASSWORD);\n"
        "  await reauth.getByRole('button', { name: 'Confirm' }).click();\n\n"
        "  const codes = main(page).getByRole('list', { name: 'New recovery codes' })",
        "  await reauth.getByRole('button', { name: 'Use a code from the app instead' }).click();\n"
        "  await page.waitForTimeout(30_000 - (Date.now() % 30_000) + 2_000);\n"
        "  await reauth.locator('input[name=code]').fill(totp(ADMIN_SECRET));\n"
        "  await reauth.getByRole('button', { name: 'Confirm' }).click();\n\n"
        "  const codes = main(page).getByRole('list', { name: 'New recovery codes' })",
    ),
    # The test provider is a separate program on an address of its own, as a real one will
    # be, not a page of the frontend.
    (
        "payment.spec.ts",
        r"await expect(page).toHaveURL(/\/mock-checkout\/[0-9a-f-]{36}$/);",
        r"await expect(page).toHaveURL(/^https:\/\/checkout\.localhost\/pay\?details=/);",
    ),
    (
        "payment.spec.ts",
        "page.getByText('Test payment page, no money moves.')",
        "page.getByText('Test payment page, no money moves')",
    ),
    (
        "payment.spec.ts",
        "return page.url().split('/').at(-1) ?? '';",
        "const packed = new URL(page.url()).searchParams.get('details') ?? '';\n"
        "  return JSON.parse(Buffer.from(packed, 'base64url').toString()).paymentId as string;",
    ),
    (
        "payment.spec.ts",
        "{ name: 'Leave pending' }",
        "{ name: 'Leave it pending' }",
    ),
    (
        "payment.spec.ts",
        "{ name: 'Fail' }",
        "{ name: 'Let the payment fail' }",
    ),
    # The provider's page keeps no records: paying there again must change nothing here.
    (
        "payment.spec.ts",
        "const paymentId = await toCheckout(page);\n"
        "  await page.getByRole('button', { name: 'Pay', exact: true }).click();",
        "await toCheckout(page);\n  const checkout = page.url();\n"
        "  await page.getByRole('button', { name: 'Pay', exact: true }).click();",
    ),
    (
        "payment.spec.ts",
        "await page.goto(`/mock-checkout/${paymentId}`);\n"
        "  await expect(page.getByText('This checkout is finished.', { exact: false }))"
        ".toBeVisible();\n"
        "  await expect(page.getByRole('button', { name: 'Pay', exact: true })).toHaveCount(0);",
        "await page.goto(checkout);\n"
        "  await page.getByRole('button', { name: 'Pay', exact: true }).click();\n"
        "  await expect(status(page, 'Payment received')).toBeVisible();\n"
        "  await expect(main(page).getByText(/^Paid: (NPR|USD) [\\d,]+$/)).toBeVisible();",
    ),
]


# Faults of the frontend itself, to be fixed there (docs/switch-over.md). Without them the
# run could not go on. Once the frontend has the fix, the text is gone, the run stops, and
# the line here can go.
FAULTS = [
    # Pages that are built in advance (`revalidate`) must not use a `no-store` request:
    # `next build` fails with "Dynamic server usage", shown as "Backend 503".
    (
        "src/server/api/http/client.ts",
        "      cache: 'no-store',\n",
        "      ...(spec.path.startsWith('/public/') ? {} : { cache: 'no-store' as const }),\n",
    ),
    # Nor may they read the visitor's request headers: an unknown address answers 200 or 500
    # ("Page changed from static to dynamic at runtime") where it must answer 404.
    (
        "src/server/api/http/client.ts",
        "spec.ctx ?? (await options.defaultContext?.().catch(() => undefined))",
        "spec.ctx ?? (spec.path.startsWith('/public/') "
        "? undefined : await options.defaultContext?.().catch(() => undefined))",
    ),
    # Photos come from the bucket, another host: the image optimiser and the page's content
    # policy must both allow it. Only on localhost does it need the last option.
    (
        "next.config.ts",
        "  images: {\n",
        "  images: {\n"
        "    remotePatterns: [new URL(`${process.env.MEDIA_URL}/**`)],\n"
        "    dangerouslyAllowLocalIP: true,\n",
    ),
    (
        "src/proxy.ts",
        "[imageSource(env.mapTileUrl)]",
        "[imageSource(env.mapTileUrl), imageSource(process.env.MEDIA_URL ?? '')]",
    ),
    # Lists have pages of 100 at most (decided for the content group).
    ("src/server/admin/faqs.ts", "      pageSize: 500,\n", "      pageSize: 100,\n"),
]


def adapt(frontend: Path) -> None:
    changes = FAULTS + [(f"e2e/{name}", old, new) for name, old, new in CHANGES]
    for name, old, new in changes:
        path = frontend / name
        text = path.read_text(encoding="utf-8")
        if text.count(old) != 1:
            msg = f"{name} changed: not found once: {old[:80]!r}"
            raise RuntimeError(msg)
        path.write_text(text.replace(old, new), encoding="utf-8")
    for path in (frontend / "e2e").rglob("*.ts"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace(*DOMAIN), encoding="utf-8")
