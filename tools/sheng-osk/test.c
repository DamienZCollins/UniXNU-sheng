// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "policy.h"
#include <stdio.h>
#include <stdlib.h>

static unsigned checks;
#define CHECK(e) do { ++checks; if (!(e)) { fprintf(stderr, "failed at %d: %s\n", __LINE__, #e); exit(1); } } while (0)

int main(void) {
    CHECK(osk_desktop(true, true, false, 501, 501));
    CHECK(!osk_desktop(false, true, false, 501, 501));
    CHECK(!osk_desktop(true, false, false, 501, 501));
    CHECK(!osk_desktop(true, true, true, 501, 501));
    CHECK(!osk_desktop(true, true, false, 501, 502));
    CHECK(!osk_desktop(true, true, false, 501, 0));
    CHECK(!osk_desktop(true, true, false, 0, 0));

    const char *app = "com.apple.TextEdit";
    CHECK(osk_client(true, true, true, true, 29, 41, app));
    CHECK(!osk_client(false, true, true, true, 29, 41, app));
    CHECK(!osk_client(true, false, true, true, 29, 41, app));
    CHECK(!osk_client(true, true, false, true, 29, 41, app));
    CHECK(!osk_client(true, true, true, false, 29, 41, app));
    CHECK(!osk_client(true, true, true, true, 0, 41, app));
    CHECK(!osk_client(true, true, true, true, 41, 41, app));
    const char *excluded[] = {NULL, "", "com.apple.loginwindow", "com.apple.SecurityAgent",
        "com.apple.authorizationhost", "com.apple.ScreenSaver.Engine", "com.apple.systempreferences",
        "com.apple.inputmethod.AssistiveControl", "local.sheng.powerpanel"};
    for (size_t i = 0; i < sizeof(excluded) / sizeof(*excluded); ++i)
        CHECK(!osk_client(true, true, true, true, 29, 41, excluded[i]));

    CHECK(osk_text("AXTextField", NULL));
    CHECK(osk_text("AXTextField", "AXSearchField"));
    CHECK(osk_text("AXTextArea", NULL));
    CHECK(osk_text("AXComboBox", NULL));
    CHECK(osk_text("AXSearchField", NULL));
    CHECK(!osk_text("AXTextField", "AXSecureTextField"));
    CHECK(!osk_text("AXTextArea", "AXSecureTextField"));
    CHECK(!osk_text("AXSecureTextField", NULL));
    CHECK(!osk_text("AXStaticText", NULL));
    CHECK(!osk_text("AXButton", NULL));
    CHECK(!osk_text("AXWebArea", NULL));
    CHECK(!osk_text(NULL, NULL));

    CHECK(osk_external("USB", false));
    CHECK(osk_external("Bluetooth", false));
    CHECK(osk_external("Bluetooth Low Energy", false));
    CHECK(!osk_external("USB", true));
    CHECK(!osk_external("Virtual", false));
    CHECK(!osk_external("I2C", false));
    CHECK(!osk_external("FIFO", true));
    CHECK(!osk_external("USB adapter", false));
    CHECK(!osk_external("", false));
    CHECK(!osk_external(NULL, false));

    CHECK(!osk_cover(OskUnknown, OskUnknown)); // No cover service or a legacy driver.
    CHECK(!osk_cover(OskUnknown, OskTrue));
    CHECK(!osk_cover(OskUnknown, OskFalse));
    CHECK(osk_cover(OskTrue, OskUnknown));
    CHECK(osk_cover(OskTrue, OskTrue));
    CHECK(!osk_cover(OskTrue, OskFalse));      // Attached but folded behind the display.
    CHECK(!osk_cover(OskFalse, OskUnknown));
    CHECK(!osk_cover(OskFalse, OskTrue));       // A retained HID service after detaching.
    CHECK(!osk_cover(OskFalse, OskFalse));

    // An old observer, a secure input session, a non-editable control, repeated
    // focus or either type of physical keyboard independently vetoes a request.
    for (unsigned bits = 0; bits < 64; ++bits) {
        bool changed = bits & 1, secure = bits & 2, read_only = bits & 4;
        bool same = bits & 8, cover = bits & 16, external = bits & 32;
        CHECK(osk_raise(29, changed ? 30 : 29, secure, !read_only, same, cover, external) == (bits == 0));
    }
    CHECK(!osk_raise(0, 0, false, true, false, false, false));
    printf("PASS %u desktop session, focus, privacy and keyboard policy checks\n", checks);
    return 0;
}
