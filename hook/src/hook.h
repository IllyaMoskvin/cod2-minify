/* Shared between the parts of cod2minify.asi. */
#ifndef COD2MINIFY_HOOK_H
#define COD2MINIFY_HOOK_H

void log_line(const char *fmt, ...);

/* crispy.c: the crispy preset's texture filtering, when cod2minify.ini asks for it. */
void crispy_install(void);

#endif
