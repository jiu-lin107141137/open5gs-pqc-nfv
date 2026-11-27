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
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <time.h>

#define MAXT 16

static int epfd;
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

int main(int argc, char **argv)
{
    if (argc < 4) {
        fprintf(stderr, "usage: %s URL ROUNDS K [STALL_MS] [WAIT_MS]\n",
                argv[0]);
        return 2;
    }
    const char *base = argv[1];
    int rounds = atoi(argv[2]), k = atoi(argv[3]);
    double stall_ms = argc > 4 ? atof(argv[4]) : 500;
    int wait_ms = argc > 5 ? atoi(argv[5]) : 3000;
    long stalls = 0, kicked_ok = 0, total = 0;
    double maxlat = 0;
    if (k < 1 || k > MAXT) return 2;
    maxlife_s = argc > 6 ? atol(argv[6]) : 0;
    burst_mode = argc > 7 ? atoi(argv[7]) : 0;
    srand(argc > 8 ? atoi(argv[8]) : 1);

    curl_global_init(CURL_GLOBAL_DEFAULT);
    printf("libcurl %s\n", curl_version());
    epfd = epoll_create1(0);
    CURLM *multi = curl_multi_init();
    curl_multi_setopt(multi, CURLMOPT_SOCKETFUNCTION, sock_cb);
    curl_multi_setopt(multi, CURLMOPT_SOCKETDATA, multi);
    curl_multi_setopt(multi, CURLMOPT_TIMERFUNCTION, timer_cb);
    curl_multi_setopt(multi, CURLMOPT_MAX_CONCURRENT_STREAMS, 1024L);

    for (int r = 0; r < rounds; r++) {
        nxf = 0;
        int kk = k;
        if (burst_mode) {
            kk = 1 + rand() % k;
            for (int i = 0; i < kk; i++) {
                add_xfer(multi, base, r, i);
                double tg = now_ms(), gap = (rand() % 4000) / 1000.0;
                while (now_ms() - tg < gap)
                    run_once(multi, 1);
            }
        } else
            for (int i = 0; i < k; i++)
                add_xfer(multi, base, r, i);
        double t0 = now_ms();
        for (;;) {
            int pending = 0;
            for (int i = 0; i < nxf; i++) pending += !xf[i].finished;
            if (!pending) break;
            if (now_ms() - t0 > wait_ms) break;
            run_once(multi, 50);
        }
        int stuck = 0;
        for (int i = 0; i < kk; i++) {
            total++;
            if (!xf[i].finished) { stuck++; continue; }
            double lat = xf[i].done - xf[i].start;
            if (lat > maxlat) maxlat = lat;
            if (lat > stall_ms) {
                stalls++;
                printf("SLOW round=%d %s %.1f ms status=%ld\n", r,
                        xf[i].tag, lat, xf[i].status);
            }
        }
        if (stuck) {
            stalls += stuck;
            for (int i = 0; i < kk; i++)
                if (!xf[i].finished)
                    printf("STUCK round=%d %s after %d ms\n", r, xf[i].tag,
                            wait_ms);
            /* Kick: one more request on the same connection. */
            add_xfer(multi, base, r, 99);
            double tk = now_ms();
            while (now_ms() - tk < wait_ms) {
                int pending = 0;
                for (int i = 0; i < nxf; i++) pending += !xf[i].finished;
                if (!pending) break;
                run_once(multi, 50);
            }
            for (int i = 0; i < kk; i++)
                if (xf[i].finished && xf[i].done >= tk) {
                    kicked_ok++;
                    printf("KICKED round=%d %s released %.1f ms after kick\n",
                            r, xf[i].tag, xf[i].done - tk);
                }
        }
        for (int i = 0; i < nxf; i++) {
            if (!xf[i].finished) curl_multi_remove_handle(multi, xf[i].e);
            curl_easy_cleanup(xf[i].e);
        }
    }
    printf("RESULT total=%ld slow_or_stuck=%ld released_by_kick=%ld "
           "max_ms=%.1f\n", total, stalls, kicked_ok, maxlat);
    curl_multi_cleanup(multi);
    curl_global_cleanup();
    return stalls ? 1 : 0;
}
