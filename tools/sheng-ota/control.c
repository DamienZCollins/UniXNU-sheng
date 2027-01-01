// SPDX-License-Identifier: BSD-2-Clause-Patent
// Minimal operator-installed macOS helper. No file, service or device names
// come from the caller. The kernel authenticates the fixed-format request.
#include <sys/types.h>
#include <sys/sysctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <time.h>

#define CONTROL "kern.unixnu_ota_control"
#define REPLY 192u
#define HEADER 320u
#define LIMIT (192u*1024u*1024u)
#define INPUT_MS 30000

static uint64_t little(const uint8_t *p,unsigned n) {
    uint64_t v=0;
    while(n) v=(v<<8)|p[--n];
    return v;
}
static int64_t now_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) return -1;
    return (int64_t)t.tv_sec*1000+t.tv_nsec/1000000;
}
// The one deadline includes the entire header, payload and final EOF.
// A stalled sender must never leave a detached helper waiting for input.
static ssize_t receive(uint8_t *p,size_t n,int64_t end) {
    struct pollfd input={.fd=STDIN_FILENO,.events=POLLIN};
    for (;;) {
        int64_t now=now_ms();
        if (now<0 || now>=end) return -1;
        int ready=poll(&input,1,(int)(end-now));
        if (ready<0 && errno==EINTR) continue;
        if (ready!=1 || (input.revents&(POLLERR|POLLNVAL)) ||
            !(input.revents&(POLLIN|POLLHUP))) return -1;
        now=now_ms();
        if (now<0 || now>=end) return -1;
        ssize_t got=read(STDIN_FILENO,p,n);
        if (got<0 && (errno==EINTR || errno==EAGAIN)) continue;
        return got;
    }
}
static int read_all(uint8_t *p,size_t n,int64_t end) {
    while(n) {
        ssize_t got=receive(p,n,end);
        if (got<=0) return 0;
        p+=got;
        n-=(size_t)got;
    }
    return 1;
}
static int status(void) {
    char text[REPLY]={0};
    size_t n=sizeof(text);
    if (sysctlbyname(CONTROL,text,&n,NULL,0) || n<2 || n>sizeof(text) ||
        text[n-1] || strnlen(text,n)!=n-1) return 2;
    for (size_t i=0;i<n-1;++i) if(text[i]<' ' || text[i]>'~') return 2;
    return puts(text)<0 ? 2 : 0;
}
int main(int argc,char **argv) {
    struct rlimit limit={0,0};
    if (argc!=2 || getuid()!=0 || geteuid()!=0 || setrlimit(RLIMIT_CORE,&limit)!=0) return 2;
    if (!strcmp(argv[1],"status")) return status();
    unsigned op=!strcmp(argv[1],"stage")?1u:!strcmp(argv[1],"confirm")?2u:
                !strcmp(argv[1],"rollback")?3u:0u;
    struct stat input;
    if (!op || fstat(STDIN_FILENO,&input) || !S_ISFIFO(input.st_mode)) return 2;
    int flags=fcntl(STDIN_FILENO,F_GETFL);
    if (flags<0 || fcntl(STDIN_FILENO,F_SETFL,flags|O_NONBLOCK)<0) return 2;
    int64_t start=now_ms();
    if (start<0) return 2;
    int64_t end=start+INPUT_MS;
    uint8_t header[HEADER]={0};
    if (!read_all(header,HEADER,end) || memcmp(header,"SHOTACT1",8) ||
        little(header+8,4)!=op || little(header+12,4)>4 ||
        !little(header+16,8) || little(header+16,8)>(uint64_t)INT64_MAX) return 2;
    uint64_t mode=little(header+12,4);
    int trial=mode==1 || mode==2;
    if ((op==1 && trial) || (op==2 && !trial)) return 2;
    for (unsigned i=44;i<(op==1 ? 64u:HEADER);++i) if (header[i]) return 2;
    uint64_t size=little(header+64+24,8);
    if (op==1 && (memcmp(header+64,"SHNGOTA1",8) || size<4096 || size>LIMIT || size%4096)) return 2;
    size_t n=HEADER+(size_t)size;
    uint8_t *request=malloc(n);
    if (!request) return 2;
    memcpy(request,header,HEADER);
    int rc=2;
    uint8_t trailing;
    if (read_all(request+HEADER,(size_t)size,end) && receive(&trailing,1,end)==0) {
        // Exactly one write request. Never retry an uncertain transaction.
        rc=sysctlbyname(CONTROL,NULL,NULL,request,n)==0 ? 0:3;
    }
    (void)memset_s(request,n,0,n);
    free(request);
    return rc;
}
