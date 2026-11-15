/* CPython's public entry point, linked with a non-executable GNU_STACK header.
 * The portable 3.13.5 executable has no GNU_STACK header; glibc 2.39 otherwise
 * requests executable thread stacks, incompatible with MemoryDenyWriteExecute.
 * Keep the original interpreter intact and use its same shared library.
 */
extern int Py_BytesMain(int argc, char **argv);
int main(int argc, char **argv) { return Py_BytesMain(argc, argv); }
