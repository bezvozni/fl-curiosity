"""Columns of the v6 gig tables, in the order the gig projection fills them and the writer inserts them."""

TABLE_COLUMNS = {
    "users": ("row_id", "observation_id", "platform_user_id", "username", "raw_json"),
    "sellers": ("row_id", "observation_id", "seller_id", "user_row_id", "raw_json"),
    "gigs": (
        "row_id",
        "observation_id",
        "gig_id",
        "seller_row_id",
        "details_url",
        "title",
        "packages_json",
        "raw_json",
    ),
    "categories": ("row_id", "observation_id", "category_id", "parent_row_id", "name", "raw_json"),
    "gig_categories": ("row_id", "observation_id", "gig_row_id", "category_row_id", "role"),
    "reviews": (
        "row_id",
        "observation_id",
        "review_id",
        "gig_row_id",
        "author_row_id",
        "rating",
        "created_at",
        "raw_json",
    ),
    "media": ("row_id", "observation_id", "gig_row_id", "position", "scope", "kind", "raw_json"),
    "media_links": (
        "row_id",
        "observation_id",
        "media_row_id",
        "url",
        "source_path",
        "requires_resolution",
    ),
}
