/*
 * Reproducer for a suspected libcurl multi_socket stall on multiplexed
 * HTTP/2 over TLS. The event integration mirrors Open5GS lib/sbi/client.c:
 * level-triggered epoll, CURLMOPT_SOCKETFUNCTION / TIMERFUNCTION,
 * HTTP/2 prior knowledge, PIPEWAIT, BUFFERSIZE 32768, one multi per peer.
 *
 * Each round adds K transfers at once, then adds nothing else until every
 * one of them finishes (no "kick" by a later request). A transfer that
 * waits longer than STALL_MS is a stall. After WAIT_MS the round is
 * abandoned: a stuck transfer is reported and then kicked by adding one
 * extra request, to see whether that releases it (as on VM A).
 *
 * usage: client URL ROUNDS K [STALL_MS] [WAIT_MS] [MAXLIFE_S] [BURST] [SEED]
 */
#include <curl/curl.h>
#include <openssl/ssl.h>
#include <sys/ioctl.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <time.h>

#define MAXT 16

static int epfd;
static curl_socket_t in_fds[64];
static int n_in_fds;
static void track_fd(curl_socket_t s, int in)
{
    int i;
    for (i = 0; i < n_in_fds; i++) if (in_fds[i] == s) break;
    if (in && i == n_in_fds && n_in_fds < 64) in_fds[n_in_fds++] = s;
    if (!in && i < n_in_fds) in_fds[i] = in_fds[--n_in_fds];
}
static long timer_ms = -1;            /* -1: no timer */
static double timer_set_at;
static int still_running;

static double now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1e3 + ts.tv_nsec / 1e6;
}

typedef struct { CURL *e; double start, done; int finished; long status;
                 char tag[32]; } xfer_t;
static xfer_t xf[MAXT + 1];
static int nxf;
static long maxlife_s;
static int burst_mode;

static size_t sink(char *p, size_t s, size_t n, void *u)
{ (void)p; (void)u; return s * n; }

static int sock_cb(CURL *e, curl_socket_t s, int what, void *cbp, void *sockp)
{
    struct epoll_event ev = {0};
    (void)e; (void)cbp;
    ev.data.fd = s;
    track_fd(s, what != CURL_POLL_REMOVE && (what & CURL_POLL_IN));
    if (what == CURL_POLL_REMOVE) {
        epoll_ctl(epfd, EPOLL_CTL_DEL, s, NULL);
        return 0;
    }
    ev.events = ((what & CURL_POLL_IN) ? EPOLLIN : 0) |
                ((what & CURL_POLL_OUT) ? EPOLLOUT : 0);
    /* Open5GS removes and re-adds the poll entry on every change. */
    epoll_ctl(epfd, EPOLL_CTL_DEL, s, NULL);
    if (sockp == NULL)
        curl_multi_assign((CURLM *)cbp, s, (void *)1);
    if (epoll_ctl(epfd, EPOLL_CTL_ADD, s, &ev) != 0)
        perror("epoll_ctl add");
    return 0;
}

static int timer_cb(CURLM *m, long t, void *u)
{
    (void)m; (void)u;
    timer_ms = t;
    timer_set_at = now_ms();
    return 0;
}

static void check_done(CURLM *multi)
{
    CURLMsg *msg;
    int left;
    while ((msg = curl_multi_info_read(multi, &left))) {
        if (msg->msg != CURLMSG_DONE) continue;
        for (int i = 0; i < nxf; i++) {
            if (xf[i].e == msg->easy_handle && !xf[i].finished) {
                xf[i].finished = 1;
                xf[i].done = now_ms();
                curl_easy_getinfo(xf[i].e, CURLINFO_RESPONSE_CODE,
                        &xf[i].status);
                if (msg->data.result != CURLE_OK)
                    fprintf(stderr, "xfer %s curl=%d %s\n", xf[i].tag,
                            msg->data.result,
                            curl_easy_strerror(msg->data.result));
            }
        }
        curl_multi_remove_handle(multi, msg->easy_handle);
    }
}

static void add_xfer(CURLM *multi, const char *base, int round, int idx)
{
    char url[512];
    xfer_t *x = &xf[nxf++];
    memset(x, 0, sizeof(*x));
    snprintf(x->tag, sizeof(x->tag), "r%d-%d", round, idx);
    snprintf(url, sizeof(url), "%s/%s", base, x->tag);
    x->e = curl_easy_init();
    curl_easy_setopt(x->e, CURLOPT_URL, url);
    curl_easy_setopt(x->e, CURLOPT_BUFFERSIZE, 32768L);
    curl_easy_setopt(x->e, CURLOPT_HTTP_VERSION,
            CURL_HTTP_VERSION_2_PRIOR_KNOWLEDGE);
    curl_easy_setopt(x->e, CURLOPT_PIPEWAIT, 1L);
    curl_easy_setopt(x->e, CURLOPT_SSL_VERIFYPEER, 0L);
    curl_easy_setopt(x->e, CURLOPT_SSL_VERIFYHOST, 0L);
    curl_easy_setopt(x->e, CURLOPT_SSLVERSION, CURL_SSLVERSION_TLSv1_3);
    curl_easy_setopt(x->e, CURLOPT_WRITEFUNCTION, sink);
    curl_easy_setopt(x->e, CURLOPT_NOSIGNAL, 1L);
    if (maxlife_s > 0)
        curl_easy_setopt(x->e, CURLOPT_MAXLIFETIME_CONN, maxlife_s);
    if (idx % 2) {   /* mix of POST and GET like AMF -> UDM */
        curl_easy_setopt(x->e, CURLOPT_POSTFIELDS, "{\"x\":1}");
        curl_easy_setopt(x->e, CURLOPT_EXPECT_100_TIMEOUT_MS, 0L);
    }
    x->start = now_ms();
    curl_multi_add_handle(multi, x->e);
}

static void run_once(CURLM *multi, int wait_ms)
{
    struct epoll_event evs[16];
    int timeout = wait_ms;
    if (timer_ms >= 0) {
        double left = timer_set_at + timer_ms - now_ms();
        timeout = left <= 0 ? 0 : (int)left + 1;
        if (timeout > wait_ms) timeout = wait_ms;
    }
    int n = epoll_wait(epfd, evs, 16, timeout);
    if (n < 0 && errno != EINTR) { perror("epoll_wait"); exit(2); }
    for (int i = 0; i < n; i++) {
        int act = ((evs[i].events & EPOLLIN) ? CURL_CSELECT_IN : 0) |
                  ((evs[i].events & EPOLLOUT) ? CURL_CSELECT_OUT : 0) |
                  ((evs[i].events & (EPOLLERR|EPOLLHUP)) ? CURL_CSELECT_ERR : 0);
        curl_multi_socket_action(multi, evs[i].data.fd, act, &still_running);
        check_done(multi);
    }
    if (timer_ms >= 0 && now_ms() >= timer_set_at + timer_ms) {
        timer_ms = -1;
        curl_multi_socket_action(multi, CURL_SOCKET_TIMEOUT, 0,
                &still_running);
        check_done(multi);
    }
}


/* Forced test. Per round: GET (A) then POST (B) on one warm connection; the
 * server answers B first, then A, ~150 ms later in one corked burst. The
 * client stops polling while the burst lands in the kernel, then runs ONE
 * transfer via curl_easy_pause(CONT) + socket_action(TIMEOUT), the way a
 * timer-driven pass would, and resumes normal epoll processing.
 * force=1 runs B (whose response is first), force=2 runs A, force=0 none. */
/* Candidate workaround: after a curl pass, if OpenSSL still buffers input
 * for a connection that has unfinished transfers, run that socket again. */
static int fix_enabled;
static long fix_kicks;
static void kick_pending(CURLM *multi)
{
    curl_socket_t done_fd[MAXT + 1];
    int ndone = 0;
    if (!fix_enabled) return;
    for (int i = 0; i < nxf; i++) {
        struct curl_tlssessioninfo *info = NULL;
        curl_socket_t fd = CURL_SOCKET_BAD;
        int seen = 0;
        if (xf[i].finished) continue;
        if (curl_easy_getinfo(xf[i].e, CURLINFO_TLS_SSL_PTR, &info) != CURLE_OK
                || !info || info->backend != CURLSSLBACKEND_OPENSSL
                || !info->internals)
            continue;
        curl_easy_getinfo(xf[i].e, CURLINFO_ACTIVESOCKET, &fd);
        if (fd == CURL_SOCKET_BAD) {
            long last = -1;
            if (curl_easy_getinfo(xf[i].e, CURLINFO_LASTSOCKET, &last) ==
                    CURLE_OK && last >= 0)
                fd = (curl_socket_t)last;
        }
        if (getenv("DEBUG_PENDING")) {
            int q = -1;
            if (fd != CURL_SOCKET_BAD) ioctl(fd, FIONREAD, &q);
            printf("dbg %s has_pending=%d pending=%d kernel=%d\n", xf[i].tag,
                   SSL_has_pending((SSL *)info->internals),
                   SSL_pending((SSL *)info->internals), q);
        }
        if (!SSL_has_pending((SSL *)info->internals)) continue;
        (void)seen; (void)done_fd; (void)ndone;
        /* Socket of this connection is not reliably queryable (8.16.0
         * returns CURL_SOCKET_BAD), so run every socket polled for input. */
        curl_socket_t fds[64];
        int n = n_in_fds;
        memcpy(fds, in_fds, sizeof(fds[0]) * n);
        fix_kicks++;
        for (int j = 0; j < n; j++) {
            curl_multi_socket_action(multi, fds[j], CURL_CSELECT_IN,
                    &still_running);
            check_done(multi);
        }
        break;
    }
}

int main(int argc, char **argv)
{
    const char *base = argv[1];
    int rounds = atoi(argv[2]), force = atoi(argv[3]);
    long stalls = 0, released = 0;
    curl_global_init(CURL_GLOBAL_DEFAULT);
    fix_enabled = argc > 4 && atoi(argv[4]);
    printf("libcurl %s force=%d fix=%d\n", curl_version(), force, fix_enabled);
    epfd = epoll_create1(0);
    CURLM *multi = curl_multi_init();
    curl_multi_setopt(multi, CURLMOPT_SOCKETFUNCTION, sock_cb);
    curl_multi_setopt(multi, CURLMOPT_SOCKETDATA, multi);
    curl_multi_setopt(multi, CURLMOPT_TIMERFUNCTION, timer_cb);
    for (int r = 0; r < rounds; r++) {
        nxf = 0;
        add_xfer(multi, base, r, 0);            /* A: GET */
        double t = now_ms();
        while (now_ms() - t < 20) run_once(multi, 1);
        add_xfer(multi, base, r, 1);            /* B: POST */
        t = now_ms();
        while (now_ms() - t < 20) run_once(multi, 1);
        if (xf[0].finished || xf[1].finished) {
            printf("round %d: answered before hold, skipped\n", r);
        }
        struct timespec ts = {0, 300 * 1000000L};
        nanosleep(&ts, NULL);                   /* burst lands, no polling */
        double tb = now_ms();
        if (force) {
            curl_easy_pause(xf[force == 1 ? 1 : 0].e, CURLPAUSE_CONT);
            curl_multi_socket_action(multi, CURL_SOCKET_TIMEOUT, 0,
                    &still_running);
            check_done(multi);
            kick_pending(multi);
        }
        while (now_ms() - tb < 2000 && !(xf[0].finished && xf[1].finished))
            run_once(multi, 50);
        for (int i = 0; i < 2; i++) {
            if (!xf[i].finished) {
                stalls++;
                printf("STUCK round=%d %s (%s) 2000 ms after burst\n", r,
                        xf[i].tag, i ? "POST" : "GET");
            }
        }
        if (!(xf[0].finished && xf[1].finished)) {
            add_xfer(multi, base, r, 99);       /* kick, like the DELETE */
            double tk = now_ms();
            while (now_ms() - tk < 2000 &&
                   !(xf[0].finished && xf[1].finished))
                run_once(multi, 50);
            for (int i = 0; i < 2; i++)
                if (xf[i].finished && xf[i].done >= tk) {
                    released++;
                    printf("KICKED round=%d %s released %.1f ms after kick\n",
                            r, xf[i].tag, xf[i].done - tk);
                }
            /* drain the kick request too */
            double tw = now_ms();
            while (now_ms() - tw < 2000 && !xf[2].finished)
                run_once(multi, 50);
        }
        for (int i = 0; i < nxf; i++) {
            if (!xf[i].finished) curl_multi_remove_handle(multi, xf[i].e);
            curl_easy_cleanup(xf[i].e);
        }
    }
    printf("RESULT rounds=%d stuck=%ld released_by_kick=%ld fix_kicks=%ld\n",
            rounds, stalls, released, fix_kicks);
    curl_multi_cleanup(multi);
    curl_global_cleanup();
    return 0;
}
