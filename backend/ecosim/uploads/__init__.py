"""Getting model data onto the server without SSH: a resumable upload from the
browser (tus protocol, api/routers/uploads.py) or a download from a link the
server fetches itself (fetch.py). Both end the same way: an archive is
unpacked safely (extract.py) into the account's data folder, ready to be
chosen as a data source.

Everything in progress lives in ``<data root>/.incoming/<id>/`` (record +
the bytes received so far), on the same disk as the data, so a finished
archive is unpacked without a copy across disks.
"""
