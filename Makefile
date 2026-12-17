PYTHON ?= python3

check:
	$(PYTHON) -m unittest discover -s tests -t . -v

demo:
	$(PYTHON) -m kvstore demo.log set name Mohamed
	$(PYTHON) -m kvstore demo.log get name
	$(PYTHON) -m kvstore demo.log stats
	rm -f demo.log

clean:
	rm -rf __pycache__ kvstore/__pycache__ tests/__pycache__ demo.log

.PHONY: check demo clean
