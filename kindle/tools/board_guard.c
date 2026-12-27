/*
 * board_guard.c — Kindle 看板模式的輸入守衛
 *
 * 1. 以 EVIOCGRAB 獨佔所有觸控裝置（含 ABS_X 或 ABS_MT_POSITION_X 的 /dev/input/event*），
 *    讓 Kindle framework 完全收不到觸控事件（看板上亂按不會開啟書本或書庫）。
 * 2. 同時獨佔電源鍵裝置（含 KEY_POWER），收到「按下」時寫入 /tmp/board_exit_request，
 *    由 update.sh 結束看板模式並恢復 Kindle 畫面；其他按鍵事件全部忽略。
 * 3. 收到 SIGTERM / SIGINT 時釋放 EVIOCGRAB 並結束。
 *
 * 編譯（靜態 musl ARM，可在 Ubuntu/WSL 用 musl.cc 工具鏈）：
 *   arm-linux-musleabi-gcc -O2 -Wall -Wextra -static -s -o board_guard board_guard.c
 */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

#define EXIT_FLAG_PATH "/tmp/board_exit_request"
#define TOUCH_FLAG_PATH "/tmp/board_touch_event"
#define MAX_DEVICES 16
#define NAME_LEN 128

#define BITS_PER_LONG (8 * sizeof(long))
#define NBITS(x) ((((x) - 1) / BITS_PER_LONG) + 1)
#define TEST_BIT(bit, arr) (((arr)[(bit) / BITS_PER_LONG] >> ((bit) % BITS_PER_LONG)) & 1)
#define IS_POWER_KEY(code) ((code) == KEY_POWER || (code) == KEY_SLEEP || (code) == KEY_WAKEUP || (code) == KEY_POWER2)

typedef struct {
    int fd;
    int is_touch;
    int is_power;
    int grabbed;
    char path[64];
    char name[NAME_LEN];
} GuardDevice;

static volatile sig_atomic_t g_stop = 0;

static void on_signal(int sig) {
    (void)sig;
    g_stop = 1;
}

static void write_exit_flag(void) {
    int fd = open(EXIT_FLAG_PATH, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd >= 0) {
        const char msg[] = "power\n";
        ssize_t ignored = write(fd, msg, sizeof(msg) - 1);
        (void)ignored;
        close(fd);
    }
}

static void mark_touch_event(void) {
    int fd = open(TOUCH_FLAG_PATH, O_WRONLY | O_CREAT | O_EXCL, 0644);
    if (fd >= 0) {
        const char msg[] = "touch\n";
        ssize_t ignored = write(fd, msg, sizeof(msg) - 1);
        (void)ignored;
        close(fd);
    }
}

static int try_grab(int fd) {
    if (ioctl(fd, EVIOCGRAB, (void *)1) == 0) return 1;
    return 0;
}

static void release_device(GuardDevice *dev) {
    if (dev->fd >= 0) {
        if (dev->grabbed) {
            ioctl(dev->fd, EVIOCGRAB, (void *)0);
        }
        close(dev->fd);
        dev->fd = -1;
        dev->grabbed = 0;
    }
}

int main(void) {
    GuardDevice devs[MAX_DEVICES];
    struct pollfd pfds[MAX_DEVICES];
    int ndev = 0;
    int touch_found = 0, touch_grabbed = 0;
    int power_found = 0, power_grabbed = 0;
    int exit_requested = 0;
    int i;

    memset(devs, 0, sizeof(devs));
    for (i = 0; i < MAX_DEVICES; i++) devs[i].fd = -1;

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    DIR *dir = opendir("/dev/input");
    if (!dir) {
        fprintf(stderr, "guard: cannot open /dev/input: %s\n", strerror(errno));
        return 1;
    }

    struct dirent *ent;
    while ((ent = readdir(dir)) != NULL && ndev < MAX_DEVICES) {
        if (strncmp(ent->d_name, "event", 5) != 0) continue;
        char path[64];
        snprintf(path, sizeof(path), "/dev/input/%.40s", ent->d_name);

        int fd = open(path, O_RDONLY | O_NONBLOCK);
        if (fd < 0) continue;

        unsigned long evbits[NBITS(EV_MAX)] = {0};
        unsigned long keybits[NBITS(KEY_MAX)] = {0};
        unsigned long absbits[NBITS(ABS_MAX)] = {0};
        if (ioctl(fd, EVIOCGBIT(0, sizeof(evbits)), evbits) < 0) {
            close(fd);
            continue;
        }
        if (TEST_BIT(EV_KEY, evbits)) ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(keybits)), keybits);
        if (TEST_BIT(EV_ABS, evbits)) ioctl(fd, EVIOCGBIT(EV_ABS, sizeof(absbits)), absbits);

        int is_touch = TEST_BIT(ABS_X, absbits) || TEST_BIT(ABS_MT_POSITION_X, absbits);
        int is_power = TEST_BIT(EV_KEY, evbits) &&
                       (TEST_BIT(KEY_POWER, keybits) || TEST_BIT(KEY_SLEEP, keybits) ||
                        TEST_BIT(KEY_WAKEUP, keybits) || TEST_BIT(KEY_POWER2, keybits));
        if (!is_touch && !is_power) {
            close(fd);
            continue;
        }

        char name[NAME_LEN] = "";
        ioctl(fd, EVIOCGNAME(sizeof(name) - 1), name);
        name[NAME_LEN - 1] = '\0';

        GuardDevice *d = &devs[ndev];
        d->fd = fd;
        d->is_touch = is_touch;
        d->is_power = is_power;
        snprintf(d->path, sizeof(d->path), "%s", path);
        snprintf(d->name, sizeof(d->name), "%s", name);
        d->grabbed = try_grab(fd);
        if (!d->grabbed) {
            /* 再試 O_RDWR（部分核心需要 write 權限才能 grab） */
            int fd2 = open(path, O_RDWR | O_NONBLOCK);
            if (fd2 >= 0) {
                if (try_grab(fd2)) {
                    close(fd);
                    fd = fd2;
                    d->fd = fd2;
                    d->grabbed = 1;
                } else {
                    close(fd2);
                }
            }
        }
        if (is_touch) {
            touch_found++;
            if (d->grabbed) touch_grabbed++;
        }
        if (is_power) {
            power_found++;
            if (d->grabbed) power_grabbed++;
        }
        fprintf(stderr, "guard: %s %s (%s) name=\"%s\"\n",
                d->grabbed ? "grabbed" : "OPEN-NO-GRAB",
                path,
                is_touch && is_power ? "touch+power" : (is_touch ? "touch" : "power"),
                name);
        ndev++;
    }
    closedir(dir);

    if (ndev == 0) {
        fprintf(stderr, "guard: no touch or power input devices found\n");
        return 1;
    }
    fprintf(stderr, "guard: devices=%d touch(found=%d grabbed=%d) power(found=%d grabbed=%d)\n",
            ndev, touch_found, touch_grabbed, power_found, power_grabbed);

    while (!g_stop) {
        for (i = 0; i < ndev; i++) {
            pfds[i].fd = devs[i].fd;
            pfds[i].events = POLLIN;
            pfds[i].revents = 0;
        }
        int pr = poll(pfds, ndev, 250);
        if (pr < 0) {
            if (errno == EINTR) continue;
            fprintf(stderr, "guard: poll error: %s\n", strerror(errno));
            break;
        }
        if (pr == 0) continue;
        for (i = 0; i < ndev; i++) {
            if (!(pfds[i].revents & POLLIN)) continue;
            struct input_event ev;
            while (read(devs[i].fd, &ev, sizeof(ev)) == (ssize_t)sizeof(ev)) {
                if (devs[i].is_touch) {
                    mark_touch_event();
                }
                if (devs[i].is_power && !exit_requested &&
                    ev.type == EV_KEY && IS_POWER_KEY(ev.code) && ev.value == 1) {
                    exit_requested = 1;
                    write_exit_flag();
                    fprintf(stderr, "guard: power key pressed, exit flag written\n");
                }
                /* 觸控事件全部吞掉，不傳給 framework */
            }
        }
    }

    for (i = 0; i < ndev; i++) release_device(&devs[i]);
    fprintf(stderr, "guard: stopped, grabs released\n");
    return 0;
}
