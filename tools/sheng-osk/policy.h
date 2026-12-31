// SPDX-License-Identifier: BSD-2-Clause-Patent
// Only facts about the current session, UI role and hardware reach this policy.
#ifndef SHENG_OSK_POLICY_H
#define SHENG_OSK_POLICY_H
#include <stdbool.h>
#include <string.h>

static inline bool osk_desktop(bool console, bool logged_in, bool locked,
                               unsigned int uid, unsigned int console_uid) {
    return console && logged_in && !locked && uid != 0 && uid == console_uid;
}

static inline bool osk_client(bool opted_in, bool trusted, bool desktop, bool regular,
                              int pid, int self, const char *bundle) {
    return opted_in && trusted && desktop && regular && pid > 0 && pid != self &&
        bundle && *bundle && strcmp(bundle, "com.apple.loginwindow") &&
        strcmp(bundle, "com.apple.SecurityAgent") && strcmp(bundle, "com.apple.authorizationhost") &&
        strcmp(bundle, "com.apple.ScreenSaver.Engine") && strcmp(bundle, "com.apple.systempreferences") &&
        strcmp(bundle, "com.apple.inputmethod.AssistiveControl") && strcmp(bundle, "local.sheng.powerpanel");
}

static inline bool osk_text(const char *role, const char *subrole) {
    return role && (!subrole || strcmp(subrole, "AXSecureTextField")) &&
        (!strcmp(role, "AXTextField") || !strcmp(role, "AXTextArea") ||
         !strcmp(role, "AXComboBox") || !strcmp(role, "AXSearchField"));
}

static inline bool osk_external(const char *transport, bool built_in) {
    return !built_in && transport && (!strcmp(transport, "USB") ||
        !strcmp(transport, "Bluetooth") || !strcmp(transport, "Bluetooth Low Energy"));
}

enum OskProperty { OskUnknown, OskFalse, OskTrue };

static inline bool osk_cover(enum OskProperty attached, enum OskProperty input_enabled) {
    // Older drivers can expose presence without reporting the hinge state.
    return attached == OskTrue && input_enabled != OskFalse;
}

static inline bool osk_raise(int observed_pid, int front_pid, bool secure_input, bool editable,
                             bool same_field, bool cover_in_use, bool external) {
    return observed_pid > 0 && observed_pid == front_pid && !secure_input && editable &&
        !same_field && !cover_in_use && !external;
}
#endif
