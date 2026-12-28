# A presigned URL carries its own clock, so staleness needs no request. Each host
# reads its URL on every first boot: an expired one brings up empty stores (core)
# or an unseeded demo. A warning, not an error, because most plans rebuild neither.
locals {
  tape_urls = {
    tape_dump_url      = var.tape_dump_url
    demo_tape_dump_url = var.demo_tape_dump_url
  }

  tape_signed_at = {
    for name, url in local.tape_urls : name =>
    try(formatdate("YYYY-MM-DD'T'hh:mm:ssZ", join("", [for p in [regex("X-Amz-Date=(\\d{4})(\\d{2})(\\d{2})T(\\d{2})(\\d{2})(\\d{2})Z", url)] : "${p[0]}-${p[1]}-${p[2]}T${p[3]}:${p[4]}:${p[5]}Z"])), null)
  }
  tape_lifetime_s = {
    for name, url in local.tape_urls : name => try(tonumber(regex("X-Amz-Expires=(\\d+)", url)[0]), null)
  }

  # True for an empty URL and for one that is not presigned (a stable address).
  tape_url_fresh = {
    for name in keys(local.tape_urls) : name => nonsensitive(
      local.tape_signed_at[name] == null || local.tape_lifetime_s[name] == null ? true :
      timecmp(plantimestamp(), timeadd(local.tape_signed_at[name], "${local.tape_lifetime_s[name]}s")) < 0
    )
  }
}

check "tape_url_fresh" {
  assert {
    condition     = local.tape_url_fresh["tape_dump_url"]
    error_message = "tape_dump_url has expired: a core rebuilt now would boot with empty stores. Run make tape and update the workspace variable."
  }
}

check "demo_tape_url_fresh" {
  assert {
    condition     = local.tape_url_fresh["demo_tape_dump_url"]
    error_message = "demo_tape_dump_url has expired: a demo host rebuilt now would boot unseeded. Run make tape and update the workspace variable."
  }

  assert {
    condition     = nonsensitive(var.tape_dump_url == "" || var.demo_tape_dump_url != "")
    error_message = "tape_dump_url is set and demo_tape_dump_url is not: core would be restored and the demo host left unseeded. make tape prints both."
  }
}
