class SourceError(Exception):
    pass


class BlobNotFoundException(SourceError):
    pass


class BlobDownloadError(SourceError):
    pass


class SourceIndexError(SourceError):
    pass
