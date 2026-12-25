# Contributing

Use a clean checkout and Python 3.11–3.14. From the repository root run

~~~sh
python -m unittest discover -s tests -v
python -I benchmarks/rc28.py --split development --output results/dev
python scripts/release_check.py
~~~

Use an unused output path for each run. For packaging changes, follow the double
build in the [README](README.md). For adapter changes, also run the affected
offline examples on Python 3.12. Never use real user data or physical input in tests.

Open a focused pull request with the failure, regression test, exact commands,
platform and remaining risks. Use synthetic fixtures. Include provenance and
license details for any new material. Contributors must have the right to
submit their changes under the [MIT license](LICENSE). Report vulnerabilities
[privately](SECURITY.md).
