from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response


class PageNumberOnlyPagination(PageNumberPagination):
    """
    DRF page-number pagination that returns page NUMBERS for next/previous
    (not URLs), matching the frontend contract:
        {"count": 42, "next": 2, "previous": null, "results": [...]}
    Query params: ?page=2&pageSize=25 (pageSize arrives as page_size).
    """

    page_size_query_param = "page_size"
    max_page_size = 100

    def get_paginated_response(self, data):
        page = self.page
        return Response(
            {
                "count": page.paginator.count,
                "next": page.next_page_number() if page.has_next() else None,
                "previous": page.previous_page_number() if page.has_previous() else None,
                "results": data,
            }
        )
