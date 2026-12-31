// SPDX-License-Identifier: BSD-2-Clause-Patent
#include "history.h"
#include <assert.h>
#include <stdio.h>
#define OPEN "2100 1 656 0 0 0\n"
#define WPA "24300 1 656 1 0 0\n"
#define OK "24900 6 0 6 149 1\n"
#define ACK "25100 8 0 5 3 0\n"
#define HEAD(n) "join-v1 records=" #n " dropped=0\n"
int main(void) {
    assert(desk_open_history(NULL)==DeskNoHistory);
    assert(desk_open_history(HEAD(1) OPEN)==DeskOpenStarted);
    assert(desk_open_history(HEAD(1) WPA)==DeskNoHistory);
    assert(desk_open_history(HEAD(5) OPEN "12100 5 3 1 2 0\n" WPA OK ACK)==DeskOpenCancelled);
    assert(desk_open_history(HEAD(4) OPEN "12100 5 3 1 2 0\n19000 1 656 2 1 0\n" OK)==DeskOpenCancelled);
    assert(desk_open_history(HEAD(3) OPEN OK ACK)==DeskOpenAddress);
    assert(desk_open_history(HEAD(2) OPEN OK)==DeskOpenLinked);
    assert(desk_open_history(HEAD(3) OPEN OK "26000 9 3 0 0 0\n")==DeskOpenLost);
    assert(desk_open_history(HEAD(2) OPEN "2500 2 656 22 0 0\n")==DeskOpenRejected);
    assert(desk_open_history(HEAD(2) OPEN "3500 3 3 1 4 0\n")==DeskOpenPending);
    assert(desk_open_history(HEAD(3) OPEN OK "25000 7 9 548 12 0\n")==DeskOpenDelivery);
    assert(desk_open_history("join-v1 records=1 dropped=2\n" OPEN)==DeskOpenGap);
    assert(desk_open_history(HEAD(1) "4294967295 1 656 0 1 0\n")==DeskOpenStarted);
    assert(desk_open_history(HEAD(1) "4294967296 1 656 0 1 0\n")==DeskNoHistory);
    assert(desk_open_history(HEAD(1) "4444 1 656 0 0 0 PRIVATE\n")==DeskNoHistory);
    assert(desk_open_history(HEAD(1) OPEN "PRIVATE")==DeskNoHistory);
    assert(desk_open_history(HEAD(2) OPEN)==DeskNoHistory);
    assert(desk_open_history(HEAD(65) OPEN)==DeskNoHistory);
    assert(desk_open_history("join-v0 records=1 dropped=0\n" OPEN)==DeskNoHistory);
    char v[9];
    assert(desk_revision("sheng/26C5035r/8gb/16k/abcd0123456789abcd0123456789abcd01234567",v));
    assert(!strcmp(v,"abcd0123"));
    assert(!desk_revision("sheng/26C5035r/8gb/16k/abcd0123456789abcd0123456789abcd0123456_",v));
    assert(!desk_revision("sheng/26C5035r/8gb/16k/abcd0123",v));
    assert(!desk_revision("sheng/26C91/8gb/16k/abcd0123456789abcd0123456789abcd01234567",v));
    puts("PASS Desk running build and open join history including personal fallback");
}
