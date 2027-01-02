# Changelog

## [0.5.5](https://github.com/balogvn/aimart/compare/v0.5.4...v0.5.5) (2027-01-02)


### Bug fixes

* **deps:** Bump the runtime group across 1 directory with 6 updates ([0acccf3](https://github.com/balogvn/aimart/commit/0acccf3b01e6a5c285acedba6040281a58824d70))
* **deps:** Bump the runtime group across 1 directory with 6 updates ([82dda4a](https://github.com/balogvn/aimart/commit/82dda4aac67cd68548a872d23447686a91e88392))
* **docker:** Bump astral-sh/uv ([469d59c](https://github.com/balogvn/aimart/commit/469d59c11c70b4442922f8da688cf4d822a229e8))
* **docker:** Bump astral-sh/uv from 0.13.15 to 0.14.0 in the docker-base-images group across 1 directory ([b12dec3](https://github.com/balogvn/aimart/commit/b12dec3c0dc631ea1df30bea1c07596bd147d1ca))

## [0.5.4](https://github.com/balogvn/aimart/compare/v0.5.3...v0.5.4) (2027-01-01)


### Bug fixes

* **api:** take requests in whole, and few at a time that hold much memory ([8793b4d](https://github.com/balogvn/aimart/commit/8793b4db180132961fae2c4b72f8ded3e434e381))
* **api:** take requests in whole, and few at a time that hold much memory ([13c1981](https://github.com/balogvn/aimart/commit/13c1981f17f85a10e0a02a5f70451b273c23375c))
* **payments:** answer quotes without waiting for facilitators they do not need ([01b2e1e](https://github.com/balogvn/aimart/commit/01b2e1e1b66c449b4c699bf6217d09cd795e8121))
* **payments:** answer quotes without waiting for facilitators they do not need ([ac77ab6](https://github.com/balogvn/aimart/commit/ac77ab646ee9833e5d337ba9acc62d3273b21a6a))

## [0.5.3](https://github.com/balogvn/aimart/compare/v0.5.2...v0.5.3) (2026-12-31)


### Bug fixes

* **api:** limit what one request may hold ([843c5d5](https://github.com/balogvn/aimart/commit/843c5d515f171fae014f4116e1633a694d11330d))
* **api:** limit what one request may hold ([ed6cf51](https://github.com/balogvn/aimart/commit/ed6cf51bf6bdff2f0a354d891bac87f5ec87a38a))
* **query:** parse SQL only where the query runs ([368fe03](https://github.com/balogvn/aimart/commit/368fe039fac418b2e014cb8e733ad7258650d5b3))
* **redact:** bound how far each start of a token is read ([b17a170](https://github.com/balogvn/aimart/commit/b17a1703019605ecf26fe786bb8413f5c6f5f61b))

## [0.5.2](https://github.com/balogvn/aimart/compare/v0.5.1...v0.5.2) (2026-12-22)


### Bug fixes

* **api:** answer a wrong method with 405 and where the API is described ([e7803cd](https://github.com/balogvn/aimart/commit/e7803cd08c1de911a63ca235d61ebfb3c349288a))
* **api:** answer a wrong method with 405 and where the API is described ([c260037](https://github.com/balogvn/aimart/commit/c2600370aa9eb1092b34ffc43d0c6385ca5bcbe3))
* **deps:** Bump the runtime group with 4 updates ([3a4057b](https://github.com/balogvn/aimart/commit/3a4057b8227726790751010463232645b78a788d))
* **deps:** Bump the runtime group with 4 updates ([5e3a477](https://github.com/balogvn/aimart/commit/5e3a4773740c870f0ab6cbc22f353c0bd751d64b))
* **docker:** Bump astral-sh/uv ([aec3dc9](https://github.com/balogvn/aimart/commit/aec3dc939b34a2527180f7db30309ce2b9e654f0))
* **docker:** Bump astral-sh/uv from 0.13.13 to 0.13.15 in the docker-base-images group ([e594920](https://github.com/balogvn/aimart/commit/e5949203b31609dba20b4a47a57025b659aba6e7))
* **docker:** upgrade shadow to 1:4.17.5-0+deb13u1 in the image (CVE-2026-150246) ([cb11573](https://github.com/balogvn/aimart/commit/cb1157397a9ff20c4d9ba5c582b9f23671b10be9))
* **docker:** upgrade shadow to 1:4.17.5-0+deb13u1 in the image (CVE-2026-150246) ([5b1da11](https://github.com/balogvn/aimart/commit/5b1da11cbcdcf4399368d6cb1443e6724ba272f1))

## [0.5.1](https://github.com/balogvn/aimart/compare/v0.5.0...v0.5.1) (2026-12-13)


### Bug fixes

* **payments:** redact credentials from facilitator text before payers and logs get it ([2455b4f](https://github.com/balogvn/aimart/commit/2455b4fc8c5ce4621265690e3d494f4a075175f8))
* **payments:** redact credentials from facilitator text before payers and logs get it ([9ae2745](https://github.com/balogvn/aimart/commit/9ae2745c1e65bc49c2751547f69047a6f2ec931f))

## [0.5.0](https://github.com/balogvn/aimart/compare/v0.4.2...v0.5.0) (2026-12-13)


### Features

* **payments:** count what became of each paid call in the demand report ([f882854](https://github.com/balogvn/aimart/commit/f882854fa280c407e215ee6e7516e9be96622a2d))
* **payments:** count what became of each paid call in the demand report ([eced7ab](https://github.com/balogvn/aimart/commit/eced7abe341e4e2491f02508999fbeb71b7d3b52))


### Bug fixes

* **docker:** upgrade glibc to 2.41-12+deb13u6 in the image (CVE-2026-136270) ([ebe6ad3](https://github.com/balogvn/aimart/commit/ebe6ad3f3e98f1d5008f08f0cbd119b89edd805f))
* **docker:** upgrade glibc to 2.41-12+deb13u6 in the image (CVE-2026-136270) ([92c0abf](https://github.com/balogvn/aimart/commit/92c0abf467b046763d9ddccfe10d39f459c63cb2))


### Documentation

* say the hosted service settles through CDP first, then xpay, then Primer ([2516d80](https://github.com/balogvn/aimart/commit/2516d80b6c04aa9eb8e7f757aa6c3dceb32ac5a9))
* say the hosted service settles through CDP first, then xpay, then Primer ([ec891e3](https://github.com/balogvn/aimart/commit/ec891e39363f20cc445a350ac238a6be3527f49f))

## [0.4.2](https://github.com/balogvn/aimart/compare/v0.4.1...v0.4.2) (2026-12-07)


### Bug fixes

* **deps:** Bump duckdb from 1.5.6 to 2.0.1 ([da00ceb](https://github.com/balogvn/aimart/commit/da00ceb3ef0f609bb2f39a7165516acd0f6bfa37))
* **deps:** Bump web3 from 7.16.0 to 8.0.0 ([403b5ff](https://github.com/balogvn/aimart/commit/403b5fffcf4786ece48c736076126cb595f6d914))
* **deps:** keep DuckDB below 2 everywhere, and restore the Apify Actor's reviewed pins ([de6295f](https://github.com/balogvn/aimart/commit/de6295f4e4dc5763b4a7a80287efadb819a7dfd0))
* **deps:** keep DuckDB below 2 everywhere, and restore the Apify Actor's reviewed pins ([59881eb](https://github.com/balogvn/aimart/commit/59881eb04576bf4e7d6facd7e1576c4b558bebaa))

## [0.4.1](https://github.com/balogvn/aimart/compare/v0.4.0...v0.4.1) (2026-12-07)


### Bug fixes

* **docker:** Bump astral-sh/uv ([56c58ab](https://github.com/balogvn/aimart/commit/56c58aba42a48c0fe0c6385db94ac74d80ef77a2))
* **docker:** Bump astral-sh/uv from 0.13.10 to 0.13.13 in the docker-base-images group ([4c17f55](https://github.com/balogvn/aimart/commit/4c17f554328554de861f7915d1da24fa51fc7e52))

## [0.4.0](https://github.com/balogvn/aimart/compare/v0.3.1...v0.4.0) (2026-12-06)


### Features

* **apify:** the Actor wraps aimart-parquet 0.3.0 and offers its output formats ([afd89c9](https://github.com/balogvn/aimart/commit/afd89c940e6ee800913986f338c3eb3986b591e0))
* **demand:** count what agents are refused and choose, and keep it across deploys ([c73478f](https://github.com/balogvn/aimart/commit/c73478f9a46927a81adc16ab52efdb1f9dc8fa4d))
* **discovery:** serve robots.txt and glama.json, and answer the MCP endpoint at a broken address ([1e7eec1](https://github.com/balogvn/aimart/commit/1e7eec1a4db145419e4a5174477ecaa1fca69af8))
* **discovery:** serve robots.txt and glama.json, and answer the MCP endpoint at a broken address ([98e0c24](https://github.com/balogvn/aimart/commit/98e0c24242c2439970077d875a1db13db6cfc1a1))


### Bug fixes

* **apify:** a restart never reports deleted files as delivered, and a failed delete is retried ([1d5f932](https://github.com/balogvn/aimart/commit/1d5f93270dce8dc66be107098066b10eaca9f530))
* **docker:** upgrade OpenSSL to 3.5.10-1~deb13u1 in the image (CVE-2026-107494, CVE-2026-124709) ([48ed920](https://github.com/balogvn/aimart/commit/48ed9203a45af500ab43828e4de03290bedc527a))
* **docker:** upgrade OpenSSL to 3.5.10-1~deb13u1 in the image (CVE-2026-107494, CVE-2026-124709) ([9683147](https://github.com/balogvn/aimart/commit/96831475394bd9ad77c197b0a6bcccf6ab2392ef))

## [0.3.1](https://github.com/balogvn/aimart/compare/v0.3.0...v0.3.1) (2026-12-02)


### Bug fixes

* **docker:** Bump astral-sh/uv from 0.13.9 to 0.13.10 in the docker-base-images group ([fb85309](https://github.com/balogvn/aimart/commit/fb85309bd3365f8591c2057cb7326675155aff64))

## [0.3.0](https://github.com/balogvn/aimart/compare/v0.2.0...v0.3.0) (2026-12-01)


### Features

* convert can also return the cleaned table as CSV, JSON, NDJSON, Excel or Markdown ([61265f0](https://github.com/balogvn/aimart/commit/61265f0ed45543be69ee88b88b5d136f2621f77f))
* convert can also return the cleaned table as CSV, JSON, NDJSON, Excel or Markdown ([c90a969](https://github.com/balogvn/aimart/commit/c90a9695edce6ff742d0e46d485a47bf477f2929))


### Bug fixes

* **docker:** Bump astral-sh/uv from 0.13.7 to 0.13.9 in the docker-base-images group across 1 directory ([dfc7ad0](https://github.com/balogvn/aimart/commit/dfc7ad0e3c08eb91741285578469cf34b36bb329))
* export wide tables without quadratic planning, and refuse what output_format cannot deliver ([739e3da](https://github.com/balogvn/aimart/commit/739e3daa37c97d76a8d0b7d38dc8f44de17fdf6c))


### Documentation

* link the published Apify Store page ([20fcfbd](https://github.com/balogvn/aimart/commit/20fcfbd475f8c4bf91b30cdf2fe2bf07071496c5))
* record the CDP Bazaar listing and the first real-money calls to every route ([4d8898b](https://github.com/balogvn/aimart/commit/4d8898b2706f6805f4e793d3f21366eb5d266a27))
* record the CDP Bazaar listing and the first real-money calls to every route ([437ec19](https://github.com/balogvn/aimart/commit/437ec192f1e9bf4de13402c9a07394e8b7afb6e0))

## [0.2.0](https://github.com/balogvn/aimart/compare/v0.1.4...v0.2.0) (2026-11-26)


### Features

* act on the agent buyer panel: convert at $0.02, quantum off by default ([10e827d](https://github.com/balogvn/aimart/commit/10e827d230678e29b3946ce65f2335255b611648))
* **apify:** sell the converter as an Apify Actor with pay-per-event charges ([fdd90ab](https://github.com/balogvn/aimart/commit/fdd90ab10da87119fd076f8ec8e7172314b9d98f))
* **apify:** sell the converter on Apify Store with pay-per-event charges ([bfcab76](https://github.com/balogvn/aimart/commit/bfcab767581a363f898a6e1fa1e1b3dad47f5732))
* CI/CD, Cloud Run deploy, docs, full test suite; fix review findings ([7f98b51](https://github.com/balogvn/aimart/commit/7f98b510ed71aba1fd1e63443fb3e037c7c12c30))
* **config:** AIMART_WORK_DIR puts each call's temporary files apart from the store ([438e5b7](https://github.com/balogvn/aimart/commit/438e5b762ebd2001dd48781050194791d693a5f1))
* conversion engine, x402 payments, MCP and REST server ([40b6380](https://github.com/balogvn/aimart/commit/40b638096b4ac9768b823b84fd6409d73b5f8f49))
* **deploy:** host on Modal instead of Google Cloud ([8c00ac9](https://github.com/balogvn/aimart/commit/8c00ac93c36d1d122865425f267a369b74625e87))
* **deploy:** keep one Modal container running ([544fd9c](https://github.com/balogvn/aimart/commit/544fd9c1854820f6c3b3ea796617463e7c0520c6))
* **deploy:** keep one Modal container running ([458622b](https://github.com/balogvn/aimart/commit/458622bc47e0842cb1ade7ce71c32d3ee3cc7e80))
* **deploy:** Modal is the host; Cloud Run stays with DEPLOY_HOST=cloudrun ([1b620fd](https://github.com/balogvn/aimart/commit/1b620fdca74b091f8fab121aca2e82ff3d3c77db))
* **payments:** settle Base through CDP's facilitator first when a key is set ([0512cf4](https://github.com/balogvn/aimart/commit/0512cf4e8e403b3a0f9ff595c3ea7809e5894b87))
* **payments:** settle Base through Coinbase's CDP facilitator first, to enter the CDP Bazaar ([8853f6b](https://github.com/balogvn/aimart/commit/8853f6bc6f6231270b3c3cf7d680e890405cacbb))
* PDF tables, demand signals, multi-file joins, published data retention ([0bf5726](https://github.com/balogvn/aimart/commit/0bf5726bbda0be8d02445216f46b0cb17127673c))
* premium quantum tier and post-quantum provenance ([d909ef1](https://github.com/balogvn/aimart/commit/d909ef12a1c9bc08e3bf49e084af45183e7bca93))
* **skills:** add the aimart-parquet skill for coding agents ([352b9cc](https://github.com/balogvn/aimart/commit/352b9cc0ad1d14db5780092e6d37d122fc8b680c))


### Bug fixes

* a bodiless upload probe is quoted; evicted GCS cache blobs expire at the TTL ([2ef4ef5](https://github.com/balogvn/aimart/commit/2ef4ef5448a584ae56a338c1db86cafc18b6886f))
* a cancelled MCP settlement deletes the output it withheld ([20dedf5](https://github.com/balogvn/aimart/commit/20dedf5eacbee4de2c3fd2c1aaa35727c0e42f7c))
* answer an unexpected exception with a typed internal_error, never its text ([4aa10eb](https://github.com/balogvn/aimart/commit/4aa10eb69374769317c44070bd6c0c603b3e07fb))
* **apify:** resume restarted runs without charging twice, and cap failing work ([ea2d5b0](https://github.com/balogvn/aimart/commit/ea2d5b0b48e483f441aabb822af7ad3a0eddddd0))
* **api:** log payment_settled only for a settlement that succeeded ([144f6ca](https://github.com/balogvn/aimart/commit/144f6ca49c41f6897c7cc423e2496c40373bda8e))
* **api:** refuse an upload whose file part is empty before the quote ([e6a939d](https://github.com/balogvn/aimart/commit/e6a939de736d567cf8166ca910c28e2109c3f0f3))
* **api:** refuse forms past Starlette's limits before the quote, typed ([d0c6f23](https://github.com/balogvn/aimart/commit/d0c6f23ad8511d4c66df73f09ddd554a31049ee7))
* **api:** the app works behind a host that passes no raw_path ([42df3ee](https://github.com/balogvn/aimart/commit/42df3ee097e1e6bef8d084ceffc8cd4a3ea2a9bd))
* **artifacts:** a local output lives until its expires_at; a non-ASCII link signature is a 404 ([3dd8e96](https://github.com/balogvn/aimart/commit/3dd8e96444f41e3483bab755bad7a3528d1a525e))
* check the upload form before quoting it ([2d1edc5](https://github.com/balogvn/aimart/commit/2d1edc57accf1679600ea501e66fd3762d7f9a6c))
* committing a settled call's outputs never fails the call ([34c7b78](https://github.com/balogvn/aimart/commit/34c7b788ce3af104db950d43b5eeb828685fb9d8))
* **config:** a setting pasted with a line break is read without it ([0524c41](https://github.com/balogvn/aimart/commit/0524c41247c3eedf68704c760b451ef7b3c4e027))
* **config:** max_decompressed_bytes is 512 MB again, so a workbook's small sheet converts ([ffc7379](https://github.com/balogvn/aimart/commit/ffc73799b1d9dff7e12e364ace9f75e5d7dc8fb6))
* **convert:** a column declared string keeps its text ([4ec6495](https://github.com/balogvn/aimart/commit/4ec64959c6b12e852b3a458b62d1958faa074547))
* **convert:** a compressed file inside a zip or a gzip is unpacked, not read as text ([edfeeb8](https://github.com/balogvn/aimart/commit/edfeeb8707570d3d1142b600b4c6aa79c40b7bb8))
* **convert:** a decimal cast that would round is a counted reject ([9d921ec](https://github.com/balogvn/aimart/commit/9d921eca41ebe05f83874df1f3b8bcb815e66ae2))
* **convert:** a decimal read from an inferred number keeps its nulls and notes ([3e60862](https://github.com/balogvn/aimart/commit/3e608627ba2107c6fcfb7e3a454f76136c3d7d20))
* **convert:** a number cast to bool must be 0 or 1 ([3f39784](https://github.com/balogvn/aimart/commit/3f39784457d4b14af8dc73054f2421d8ee0a643b))
* **convert:** an option a file's format never reads is not refused before the quote ([5ecb6ac](https://github.com/balogvn/aimart/commit/5ecb6ac35ca127db529879e370fd062803e743f1))
* **convert:** expected_schema over a table with no rows or no values is not a 500 ([0efa41c](https://github.com/balogvn/aimart/commit/0efa41c6b0ec172121f434de80c4e479fcfe37fc))
* **convert:** say what a typed timestamp cast assumed about zones ([9c8fb71](https://github.com/balogvn/aimart/commit/9c8fb71130e2cb8ed2466c92bd23beaef7b80f9f))
* **convert:** say when a timestamptz cast assumed UTC for naive values ([6ed357d](https://github.com/balogvn/aimart/commit/6ed357d3c224546e1b2cc3c2194b77dd7f0eb991))
* copy an upload to disk only once it holds a job slot ([5f984a5](https://github.com/balogvn/aimart/commit/5f984a581e24245aefcdb69f8e7d23ee70ef4cba))
* **csv:** a read_csv error names no server path ([d1d477f](https://github.com/balogvn/aimart/commit/d1d477f16a0adaa83d35b2c46ac83e37c1830450))
* delete withheld outputs; quote only served, valid calls ([77a3ff2](https://github.com/balogvn/aimart/commit/77a3ff2e0dc9d24f391af0dce3fbc392a1194e0d))
* **delimited:** skip the blank lines the sniffer skipped before the header ([969e070](https://github.com/balogvn/aimart/commit/969e07045e9bb1d44879df6f35dda983232919da))
* **deploy:** accept cross-project secret paths; print every variable in the gh block ([933af4c](https://github.com/balogvn/aimart/commit/933af4c74ba456e990b2d00d2424e393f9b30af4))
* **deploy:** Cloud Run's request timeout is the 300 s payment window ([839fe74](https://github.com/balogvn/aimart/commit/839fe74a5ec8848d9f1f30404504fa8cf87df7b3))
* **deploy:** first Modal deploy: client 1.6.3, pasted line breaks, clear token errors ([2b554c5](https://github.com/balogvn/aimart/commit/2b554c55bfdbb9f4b73e105bfcbfaaf687cfff4d))
* **deploy:** make the Modal service about four times cheaper to keep awake ([4019a49](https://github.com/balogvn/aimart/commit/4019a49916a613eef4f2ad68f16c84aaacc94ec8))
* **deploy:** Modal client 1.6.3, and the deploy says what is wrong with its inputs ([a7806d5](https://github.com/balogvn/aimart/commit/a7806d541a9ae8bee5f3476665bcf04127fb8ed9))
* **deploy:** pass AIMART_JOB_MEMORY_LIMIT_MB from a GitHub variable ([39100b3](https://github.com/balogvn/aimart/commit/39100b325f29d0ee896b129d09222135c34d83cc))
* **deploy:** reserve a quarter core and 512 MiB on Modal, not Cloud Run's shape ([4310ba3](https://github.com/balogvn/aimart/commit/4310ba3a20f2631685614a2e7b32628bed8ce290))
* **deploy:** selftest before the address check; a failed deploy prints the app's log ([584da4f](https://github.com/balogvn/aimart/commit/584da4f43829778b8785b9c076ca8a8c65a3a417))
* **deps:** Bump the runtime group across 1 directory with 7 updates ([ad81faa](https://github.com/balogvn/aimart/commit/ad81faa90d6e8200736fc96de7144a25bc64a547))
* **deps:** Bump the runtime group across 1 directory with 7 updates ([25ae356](https://github.com/balogvn/aimart/commit/25ae356051a60c84d154c373457a76d672199697))
* **deps:** Bump the runtime group with 5 updates ([15c2b68](https://github.com/balogvn/aimart/commit/15c2b68069f54c0cdb26d65bdbe13ca404e62952))
* **deps:** Bump the runtime group with 5 updates ([f91f04b](https://github.com/balogvn/aimart/commit/f91f04bd62c12c3e579a78416c6403921a16d0a0))
* **deps:** Bump types-requests from 2.33.0.20261006 to 2.33.0.20261030 ([aad3752](https://github.com/balogvn/aimart/commit/aad3752c93352886987c71592ffe6e546a5f52f6))
* **deps:** Bump types-requests from 2.33.0.20261006 to 2.33.0.20261030 ([546494b](https://github.com/balogvn/aimart/commit/546494bab05efbb9bdc9f5c08dde7d13ba5c810d))
* **deps:** certifi 2026.10.23 and pyasn1 0.6.5 for known advisories ([4e89d56](https://github.com/balogvn/aimart/commit/4e89d5667d284828d1040ceb7608f444b8069dc6))
* **deps:** opentelemetry-api 1.45.2 for CVE-2026-126360 ([8557021](https://github.com/balogvn/aimart/commit/8557021d257c5be8a63a136a81c3a572ca87995b))
* **detect:** a PDF with a BOM or junk before its header is a PDF, not CSV ([21ec054](https://github.com/balogvn/aimart/commit/21ec05409247d8152f303461ca621fd22a8653a1))
* **discovery:** make what catalogs and directories read about the live service true ([83bd64f](https://github.com/balogvn/aimart/commit/83bd64fd68806d69503b33fabe056f4a232e88c7))
* **discovery:** what catalogs read about the service is true and works ([282da79](https://github.com/balogvn/aimart/commit/282da790bf8658912e0e3b2fc91e56bf15ff70d1))
* **docker:** Bump astral-sh/uv ([85dbf0d](https://github.com/balogvn/aimart/commit/85dbf0d1a709d52abff60983be6746c2965a422a))
* **docker:** Bump astral-sh/uv from 0.13.0 to 0.13.7 in the docker-base-images group across 1 directory ([0407031](https://github.com/balogvn/aimart/commit/04070312af454bf587c28e59a8212293763cc28d))
* **docker:** python 3.13.18 base and zlib1g from trixie-security for known CVEs ([9a88543](https://github.com/balogvn/aimart/commit/9a885435feca8f0d239f0628477b1996372bd2c2))
* **docker:** upgrade libzstd1 for CVE-2026-124851 ([b218277](https://github.com/balogvn/aimart/commit/b2182777efc4921ebdadd606efe423bdc0cb9818))
* **engine:** DuckDB out of memory while converting is an unpaid 413 ([cefdd1f](https://github.com/balogvn/aimart/commit/cefdd1f973b4b0c2425efbbb5da24b88ff08d25a))
* **engine:** refuse impossible convert options in the schema; report columns by position ([b11f34c](https://github.com/balogvn/aimart/commit/b11f34c39337caaf064fbfde8958437a84da3cb6))
* **errors:** one InternalError for the isolated job and the REST and MCP backstops ([d954fba](https://github.com/balogvn/aimart/commit/d954fba7d8dc051e061d92f579d8ffa3c000ee2c))
* **errors:** one path-stripping helper for every message built from exception text ([898f24a](https://github.com/balogvn/aimart/commit/898f24a1abf9e061ef2a9caf77e4e127a1ed607a))
* **example:** say why a paid call was refused, in one line, whatever the 402 carries ([4f6ddc8](https://github.com/balogvn/aimart/commit/4f6ddc80e10e3602457412225bce72fe4618738b))
* **infer:** a zone name no longer shifts the naive values after it ([2b5ede7](https://github.com/balogvn/aimart/commit/2b5ede73b60d5448671bcc7e4a425de269620026))
* **infer:** an expected_schema cast decides the number convention per column ([9f1319e](https://github.com/balogvn/aimart/commit/9f1319e98da303d13b4f6c3db70ff788a2b4563e))
* **infer:** decide the decimal convention per file before the delimiter ([740ddae](https://github.com/balogvn/aimart/commit/740ddae6ba27175354c9ce69572b1919d8f04435))
* **infer:** never charge for numbers or times read in the wrong convention ([91d4afa](https://github.com/balogvn/aimart/commit/91d4afa4088aef6d10251821ec81c35cbed8bda5))
* **infer:** only one-sided evidence overrides the dialect's decimal convention ([c5237d3](https://github.com/balogvn/aimart/commit/c5237d339901ee149e2f2600ff0501795f70b596))
* **infer:** only proof from the file's other columns overrides the dialect's decimal convention ([6984bd9](https://github.com/balogvn/aimart/commit/6984bd93df3613759a95faa4944329bf1a17e61f))
* **infer:** read only unambiguous zones; never let ICU guess an abbreviation ([e8375af](https://github.com/balogvn/aimart/commit/e8375af21db4ce2a70e8a684893093975c935d92))
* **infer:** read the US zones in POSIX form (EST5EDT) as the IANA names they are ([57c8f90](https://github.com/balogvn/aimart/commit/57c8f9023b4a66b68addb5c7621a45b1d98a7352))
* **infer:** report what expected_schema casts rejected and assumed ([57041ed](https://github.com/balogvn/aimart/commit/57041eddceb371060e8f0357778954b527dbed67))
* **infer:** test null and bool tokens with list_contains, not IN lists ([4447bd6](https://github.com/balogvn/aimart/commit/4447bd6e996357892be717a9b2745a251d97676b))
* **inspect:** a range Python cannot hold is unknown, not a 500 ([d77da36](https://github.com/balogvn/aimart/commit/d77da36086ea57345f69b7a419a886b217785c9d))
* **isolate:** cap each isolated job's memory with an RSS watchdog ([9bdf17b](https://github.com/balogvn/aimart/commit/9bdf17b97533b37060b81770ac62dcfafd2fbe82))
* **isolate:** default the job memory cap to the configured setting ([88e1804](https://github.com/balogvn/aimart/commit/88e18040f55c05f4aead3cda96a936907011badd))
* **isolate:** the job cap counts its temporary files; crash logs carry no exception text ([17d08a9](https://github.com/balogvn/aimart/commit/17d08a9769fd7744a7701ee386a497c639354c68))
* **json:** a forced 'utf-8' is checked to the end, not cut by DuckDB's lenient pass ([ea2eeba](https://github.com/balogvn/aimart/commit/ea2eeba8733a17608cbf5566df4b3b7cb485c9b6))
* **json:** bytes that are not the UTF-8 options.encoding names are an unpaid 422 ([d4492e6](https://github.com/balogvn/aimart/commit/d4492e695dafa392c611c9f66e39164ba4127434))
* **json:** keep nested keys that differ only by letter case ([ebfef59](https://github.com/balogvn/aimart/commit/ebfef591f200a2d46eeaff0baa908f79641d5e27))
* **json:** rename case-variant keys only where DuckDB reads a STRUCT ([48c7021](https://github.com/balogvn/aimart/commit/48c702127ecd99d10da417b1bca7b4d1070d3c5f))
* **limits:** a workbook's XML has its own 512 MB cap; streams are capped at 256 MB again ([0c4cd16](https://github.com/balogvn/aimart/commit/0c4cd1613580fe2778760c2f5b6ef02d808be6c6))
* **mcp:** a failed settlement's receipt names the transaction the facilitator named ([1e2cdf5](https://github.com/balogvn/aimart/commit/1e2cdf5f18e9f946497e173a24cf89c8908366e4))
* **mcp:** an undeclared filename is let through, as it names the input only ([6db5354](https://github.com/balogvn/aimart/commit/6db53540a879c6f685c433895a4425e1c83d2753))
* **mcp:** convert_to_parquet takes an artifact_id; hints name only a surface's inputs ([7ef77b4](https://github.com/balogvn/aimart/commit/7ef77b4ef655e9c222907995d81df7abdea2f826))
* **mcp:** refuse an argument a paid tool does not declare, before the quote ([5611f5c](https://github.com/balogvn/aimart/commit/5611f5ce5294c227b5b820de10166623bc8b249a))
* never charge for a dead artifact; delete expired GCS blobs; cap call inputs ([9a6e6bf](https://github.com/balogvn/aimart/commit/9a6e6bf00f872be9fa79c62a7f84cdd2249c56dd))
* never evict what a call is reading, a fresh output, or an unsettled one ([aa2cd57](https://github.com/balogvn/aimart/commit/aa2cd572e250e749ce803b65259c3011c8f00dca))
* **payments:** a network moves only on an answer; Permit2 kinds are not given Base ([2bd211b](https://github.com/balogvn/aimart/commit/2bd211be24cd8612a7f11afe4a50729d770fe599))
* **payments:** a paid REST response whose client has disconnected is not settled ([d83c738](https://github.com/balogvn/aimart/commit/d83c738791d8c7ac9f9eeb7c87cee35ce5c2a5a8))
* **payments:** a receipt always states the amount that was settled ([db5c947](https://github.com/balogvn/aimart/commit/db5c947f49b5a605c1d0a1f2dd6e8a06bf6e1b3c))
* **payments:** a receipt always states the amount that was settled ([b9f06aa](https://github.com/balogvn/aimart/commit/b9f06aa70a83ae26451bfb552747a802a786b542))
* **payments:** an 'exact' receipt names the quoted amount, whatever the facilitator states ([63f8ada](https://github.com/balogvn/aimart/commit/63f8ada0d085fef4a68da44f79876701c839c833))
* **payments:** believe a facilitator that settled, however it words its answer ([e1ffbb2](https://github.com/balogvn/aimart/commit/e1ffbb28ef1813fbf7c7ff60b9738393b11b0afe))
* **payments:** fall verify through to the next facilitator when CDP fails it ([3cb696a](https://github.com/balogvn/aimart/commit/3cb696aaa3dfed97a21e6fbee03158c3765c0b96))
* **payments:** handle CDP's settle failures safely before CDP goes live ([6f291bc](https://github.com/balogvn/aimart/commit/6f291bc2679683ff40bf21432d9a7771afc82d93))
* **payments:** keep a pending settlement's transaction, and rest CDP on its own stated failures ([c998263](https://github.com/balogvn/aimart/commit/c99826371e4e9a4299d120b91da5989600361cbd))
* **payments:** log a refusal that names a transaction, and record what is not solved ([d7aa60a](https://github.com/balogvn/aimart/commit/d7aa60a4aea0ea199ae4db7042111fdbd567c9f5))
* **payments:** mainnet defaults are xpay, Primer, then Dexter ([6c58573](https://github.com/balogvn/aimart/commit/6c58573c1b7cbeab0a3f46d219f2ea797836b7c5))
* **payments:** mainnet readiness: working facilitators, and one dead facilitator no longer blocks payments ([7364b5f](https://github.com/balogvn/aimart/commit/7364b5f09fbb794beae8a21442c6c1b3e79978ba))
* **payments:** MCP answers a facilitator outage with the typed payments_unavailable ([a2ff25c](https://github.com/balogvn/aimart/commit/a2ff25cbd2e5c62b8e3178919dbe74bc67a00beb))
* **payments:** one facilitator failing GET /supported no longer refuses every paid call ([d6ec20a](https://github.com/balogvn/aimart/commit/d6ec20af7f35e2b7fee8c3be3330eb5ad7b59d8d))
* **payments:** read CDP's settle rejections and move Base off a CDP whose settle fails ([689f6cc](https://github.com/balogvn/aimart/commit/689f6cc70bf36e3d4454057c6798a0e53dbe0ba8))
* **payments:** read every facilitator's settle answer safely, and state exact receipts ([3000bee](https://github.com/balogvn/aimart/commit/3000bee19771f82f4f28567af2a9e8cbab744c4a))
* **payments:** say when a pending settlement settled, and rest only CDP after a failed settle ([0bac692](https://github.com/balogvn/aimart/commit/0bac692749029b81ec0be1cf5492fdf0d08fa29e))
* **payments:** settle without a boolean success only on a real transaction id and no refusal ([5fa2974](https://github.com/balogvn/aimart/commit/5fa2974690a29a6df4eae940d2384bb0971c6536))
* **pdf:** a different table's header atop the next page is no spilled row ([a84df39](https://github.com/balogvn/aimart/commit/a84df3986ca09d84d69f0acf6e32d47579413fbb))
* **pdf:** a new table's header atop the next page is never a running title ([9f2c992](https://github.com/balogvn/aimart/commit/9f2c992d0107e5d942f56630d37af52ef746225b))
* **pdf:** a running page title above a continuation page is a caption ([680cdb7](https://github.com/balogvn/aimart/commit/680cdb75afc55272cfee19b6af365c0d7d38c1af))
* **pdf:** a spilled row ends at the next table's header; rows it cannot place are split off ([9fac58d](https://github.com/balogvn/aimart/commit/9fac58d00a4872156618e67769724ca9a30eb425))
* **pdf:** a wide '(continued)' title on continuation pages no longer splits the table ([455af12](https://github.com/balogvn/aimart/commit/455af12eb6c226e3367714aa484dea221c201d71))
* **pdf:** bound form XObject recursion and page count; never leak the PDF's file ([3bb0aeb](https://github.com/balogvn/aimart/commit/3bb0aeb66f8ba49f00970fc1a712ccb191749fdd))
* **pdf:** bound hostile PDFs and fix header, fallback and continuation errors ([46954d7](https://github.com/balogvn/aimart/commit/46954d7fb5320fa48c6b718e87832b458889d04a))
* **pdf:** charge the table search to the page and document budget ([a955147](https://github.com/balogvn/aimart/commit/a955147d02a489fb7cca45863d07169e093e3796))
* **pdf:** keep a blank-corner header and year headers; search borderless tables only when no ruled one ([7f91ab2](https://github.com/balogvn/aimart/commit/7f91ab236984ca729a1fd2045c7a5718f3a349e8))
* **pdf:** keep every row of a borderless table: no data row as header, titled and spilled pages ([6b5a217](https://github.com/balogvn/aimart/commit/6b5a21740f4f2895b4049045ae911d12c4467000))
* **pdf:** merge a page under a line only on evidence that it is no header ([d4d0ad0](https://github.com/balogvn/aimart/commit/d4d0ad0a5563aa5e28e4e2122b5270cd5e1bb698))
* **pdf:** never take a new table's header on the next page as body or a title as data ([9e46d7e](https://github.com/balogvn/aimart/commit/9e46d7e81c444b86e33ed28f123509a3ee3dd77f))
* **pdf:** only 'continued', page 1's line or a page label tie a title to the table ([d13688e](https://github.com/balogvn/aimart/commit/d13688e70bccf4c0d70bac4e6c74928743ddbba7))
* **pdf:** only a first row naming something is a header printed on every page ([0fe6546](https://github.com/balogvn/aimart/commit/0fe6546273ede6bb31aba9cbc621fa525619080a))
* **pdf:** pick the header by the columns it names; merge a one-row spill ([c47908c](https://github.com/balogvn/aimart/commit/c47908c9bc4b1c5eb146cb895951df83d2a596bc))
* **pdf:** say borderless tables are read only when no page has a ruled one ([c4be891](https://github.com/balogvn/aimart/commit/c4be89155c00e4138f0907273bca497bc303f51a))
* **pdf:** stop path-by-path walks over shared objects ([354b5c9](https://github.com/balogvn/aimart/commit/354b5c94545f1216649845263e9bd7fd4b7aa602))
* **privacy:** delete expired outputs when the service starts ([4c74ea3](https://github.com/balogvn/aimart/commit/4c74ea3b048da6d40248f7b33ec5d9f3de73235b))
* **privacy:** retention text states when the hosted service deletes expired outputs ([2c51a7d](https://github.com/balogvn/aimart/commit/2c51a7d032b027cd862180fb6a22207fc33940ab))
* **readers:** a gzip of text that is not UTF-8 is counted to its end before it is transcoded ([d53a339](https://github.com/balogvn/aimart/commit/d53a33962350e75af0886ef8c80f078b626d4a09))
* **readers:** messages from gzip, zip, workbook, SPSS/Stata/SAS, JSON and download errors carry no path ([8f7b3a5](https://github.com/balogvn/aimart/commit/8f7b3a5b386dea8051d211f8d7ff0477190967d0))
* **readers:** text is read as text whatever its name, not inflated by '.gz' ([f3231a2](https://github.com/balogvn/aimart/commit/f3231a2fca290f7844b7e4f4b99c95f388a4ecf7))
* **recipes:** never report a possibly settled payment as "no payment made" ([adc20d9](https://github.com/balogvn/aimart/commit/adc20d92cc543a7e9c7b0da42dd26a95956b212d))
* refuse inline bytes that cannot be Parquet before quoting inspect, preview, query ([5d70cf8](https://github.com/balogvn/aimart/commit/5d70cf8a99294f11b49b6476de234e5c0a861c2a))
* refuse requests that can only fail before the price quote ([8a066c7](https://github.com/balogvn/aimart/commit/8a066c72e647b09358948c1166acb6ad50c9a42d))
* refuse undecodable base64, unreadable JSON and overlong encodings before the quote ([e4ded90](https://github.com/balogvn/aimart/commit/e4ded905891455abd5d77e25c126d127d0a72b92))
* **registry:** restore server.json's mainnet-only networks and hosted remote ([546d9ae](https://github.com/balogvn/aimart/commit/546d9ae3866265d50dd21f76535647cb354a4d28))
* **release:** pass the Modal token to the called deploy workflow ([f91f35c](https://github.com/balogvn/aimart/commit/f91f35ccfc1c3fc37b053d8b7d2b1dcbf8726bd4))
* **release:** pass the Modal token to the called deploy workflow ([c303037](https://github.com/balogvn/aimart/commit/c303037fe75b845da6c429788f0c7b28510e446e))
* **release:** restore server.json, and stop a release that changes more than versions ([0b0fef8](https://github.com/balogvn/aimart/commit/0b0fef88f06e6d7761ac52c7830c1d6baadf886b))
* **safety:** a later gzip member's header DuckDB cannot hold is unpacked by Python ([3298e73](https://github.com/balogvn/aimart/commit/3298e7319d320622b10aa8795fcbaf492b634944))
* **safety:** a stream that cannot be inflated is a typed 422, not a bare 500 ([faaeaed](https://github.com/balogvn/aimart/commit/faaeaed1a1bc5ed9531863a8950c475f2c5d3d63))
* **safety:** DuckDB reads a gzip of one member; any other gzip is unpacked as at d83c738 ([02fc740](https://github.com/balogvn/aimart/commit/02fc740e0da857d9a1320d63159101f9076b8672))
* **service:** a convert's input is on the job's disk once ([7940b8b](https://github.com/balogvn/aimart/commit/7940b8b68327960b8b4fd50b591b1080d082f2e7))
* **service:** a queued call gives up after queue_wait_s, inside the payment window ([42194d5](https://github.com/balogvn/aimart/commit/42194d53b245aaf07536f82c0d5b1fe4c7c9acca))
* **service:** a queued call waits as long as its payment window leaves it ([b6218c8](https://github.com/balogvn/aimart/commit/b6218c8a2347a7098a34f8110632425a2acd25ce))
* **service:** refuse an option only for the format the engine will read the input as ([2f4cd43](https://github.com/balogvn/aimart/commit/2f4cd43c41b8fcb532178d60d54df241b3962ec4))
* **sources:** a data: URL with any base64 parameter is decoded ([8eff627](https://github.com/balogvn/aimart/commit/8eff6270e6bdc8001df412dec947af7ef8706ff1))
* **sources:** a URL with a space is fetched as a browser sends it ([417926c](https://github.com/balogvn/aimart/commit/417926c0f621744a9848bb4420d7979408e5a9ba))
* **sources:** all of a call's URL downloads share one fetch_timeout_s ([86a78c5](https://github.com/balogvn/aimart/commit/86a78c531f926836a1188b4dc00d038db6c7e929))
* **sources:** decode content_base64 exactly, or refuse it before the quote ([a6a8ab6](https://github.com/balogvn/aimart/commit/a6a8ab60dbe7602c0d9380cb5b275703a6e3ba65))
* **sources:** follow a Location's tab as WHATWG does; a space in userinfo is no host problem ([163dd23](https://github.com/balogvn/aimart/commit/163dd233fa21c9e4dccb0e54e2c326af7f0a36a2))
* **sources:** only time spent downloading counts against fetch_timeout_s ([001856f](https://github.com/balogvn/aimart/commit/001856f79224cc1e4c89f8785bccdebda5637925))
* **sources:** refuse URLs that can never be fetched with url_not_allowed ([8ac1a6e](https://github.com/balogvn/aimart/commit/8ac1a6efda87232639de706fe15bfbeec6cd493c))
* **tabular:** bound preview decode and nested results, type unregistrable inputs ([bc36832](https://github.com/balogvn/aimart/commit/bc368322152aba55bc1a6cba9f49eeb2b05f1d8c))
* **tabular:** cap preview batches that hold text; cover render fallbacks ([683a64b](https://github.com/balogvn/aimart/commit/683a64b4269d72dc3455e89f789f6a4bfb8b77a5))
* **tabular:** keep the Arrow scan for column chunks DuckDB reads whole ([1a0d29b](https://github.com/balogvn/aimart/commit/1a0d29b13192c3a2cbb17368be895325797b2d15))
* **tabular:** positional rows, bounded result memory, typed non-Parquet errors ([66a500e](https://github.com/balogvn/aimart/commit/66a500e53a867029e640035d1ae684e34650c0d3))
* **tabular:** scan query inputs with DuckDB's Parquet reader; cut long map keys ([18e2e21](https://github.com/balogvn/aimart/commit/18e2e210ceacce0ebe59acb9d2924cc6197e2f25))
* **tabular:** type Arrow errors from a query; no server path in preview errors ([5f69ab5](https://github.com/balogvn/aimart/commit/5f69ab5275271b13e64f1fdae8bf7bc34865d736))
* **text:** a decompressed stream is deleted once its UTF-8 copy is written ([65183f0](https://github.com/balogvn/aimart/commit/65183f08dc607f152149edc4be2526eb5d361fa9))
* **text:** an encoding name with a NUL is a typed 400 before the quote ([a29857c](https://github.com/balogvn/aimart/commit/a29857caec823ad1be90db9b96c3de96bf9b7210))
* **text:** keep 3.12's reason when a forced utf-16/utf-32 file has no BOM ([9123a65](https://github.com/balogvn/aimart/commit/9123a6553f9d71af75d235007cda7d4935d6c298))
* the query sandbox no longer reveals the server's home directory ([6a0851f](https://github.com/balogvn/aimart/commit/6a0851f7b7e8ff48f16a401a3108482d572deb54))
* track a paid call's outputs only when there is a store to settle them in ([f6f5e2b](https://github.com/balogvn/aimart/commit/f6f5e2bd11be744ca37c9ad2eecbfdb41218ca50))
* wire the review fixes together across areas ([e8d228e](https://github.com/balogvn/aimart/commit/e8d228e78210f6ee79102a0cc2340e3433f4854d))


### Performance

* **infer:** compute each column's cleaned text once in the statistics queries ([d2cba78](https://github.com/balogvn/aimart/commit/d2cba786c2e71a73aa00692359de3fcd0dc2c263))
* **json:** match record keys to columns without a second structure pass ([2c5bb62](https://github.com/balogvn/aimart/commit/2c5bb62778ea141495668562800ab6bcb7fc8c62))
* keep a CSV's text off the RAM disk (1886f60), with its fixes ([d5a3598](https://github.com/balogvn/aimart/commit/d5a35984187db4963396938b9247e371aafbb128))
* keep a CSV's text off the RAM disk /tmp ([1886f60](https://github.com/balogvn/aimart/commit/1886f606bc3001a77c1c10e213e1dea307305b10))
* keep CSV conversion memory flat as files grow ([0233294](https://github.com/balogvn/aimart/commit/023329485322de8c2f4bd552e8bcdd47f77adf16))


### Documentation

* a key-free way to make the listing payment, and no wallet key in shell history ([65899a1](https://github.com/balogvn/aimart/commit/65899a151200af312d2cbde621eacb978c3d0bec))
* **adr:** amend 0003 with the 2026-11 facilitator survey and the tolerant initialisation ([f4e3ea6](https://github.com/balogvn/aimart/commit/f4e3ea662742465044580aa57696f938b76d0c08))
* **agents:** a test that encoded the bug is updated with its reason, never loosened ([bebfe33](https://github.com/balogvn/aimart/commit/bebfe334216d3ca9e640fe3db0b3e646b0bef145))
* **agents:** fold the review fixes into the code map and guarded bug classes ([725e95a](https://github.com/balogvn/aimart/commit/725e95a2d76c852f8d391d1eaf47ce76c967418c))
* **agents:** known gaps left after the CSV follow-up ([89a5331](https://github.com/balogvn/aimart/commit/89a5331b65ae86aa1411daa61debe8a821fc9d5b))
* **agents:** the readers name DuckDB's compression, gzip header limit, count_if and decode guards ([0a0f26d](https://github.com/balogvn/aimart/commit/0a0f26d508b5030dae4e0fb7c52b90dbf3145b6c))
* an oversized content_base64 meets the 16 MB body limit first ([b85a5f0](https://github.com/balogvn/aimart/commit/b85a5f0fbc3bfba23f1a9d9641a50216d9ab7aae))
* **apify:** add the owner's Apify Store steps and list the channel ([2ba3f1b](https://github.com/balogvn/aimart/commit/2ba3f1bc2f918b4c9cd99e663a6baf757a0af599))
* bring security, payments and ADR 0007 up to the merged fixes ([b58b8b2](https://github.com/balogvn/aimart/commit/b58b8b28e4d537942f857dbd16f376cf6c99d19d))
* CSV size limits from measurements at the merged head ([b85b403](https://github.com/balogvn/aimart/commit/b85b403afb04c15337af5efa5dc9b2ada6b4afae))
* describe the merged data fixes (decimal ties, unread zones, PDF page tops) ([0c47ada](https://github.com/balogvn/aimart/commit/0c47adac532248ca753488980fe1600a98984608))
* describe the merged validate and isolate fixes as the code behaves ([7b95c67](https://github.com/balogvn/aimart/commit/7b95c675e960bf1899b84978d4bec2e5f90e29cd))
* **discovery:** /llms.txt says which inputs each MCP tool takes ([ae66ce8](https://github.com/balogvn/aimart/commit/ae66ce8c4a74c90978fbb87ba68a3f9d44e4a6cc))
* **discovery:** list Apify Store as section 5a, before the facilitator catalogs ([bfcb222](https://github.com/balogvn/aimart/commit/bfcb222fcb736b2c08302b65497217213e22a9d4))
* **discovery:** where the service is listed, and what each channel needs today ([cc141a7](https://github.com/balogvn/aimart/commit/cc141a7d2b2c06f2fc11c675df277efe9559679a))
* expires_at is when an artifact becomes unreachable, not when it is deleted ([e46be9d](https://github.com/balogvn/aimart/commit/e46be9df7f6036693c80535155c41a6c05516bc8))
* how to list the service in the CDP Bazaar, and what CDP's fee costs ([92299dc](https://github.com/balogvn/aimart/commit/92299dc4d45d66433ef9900021fdac58c1b3b229))
* **infer:** record the column-level convention and the no-rounding rule ([3859c84](https://github.com/balogvn/aimart/commit/3859c847112ec8c17e9da080389e7cdced64396b))
* joined tables take a Parquet url; quantum serving needs the switch too ([8197c71](https://github.com/balogvn/aimart/commit/8197c71778fed85d944eb961939f1565500ea138))
* lead with what cautious buyers look for: fixed prices, no charge for failures, receipts ([e8779dd](https://github.com/balogvn/aimart/commit/e8779dd1c580c3dce4875165cfa44c883e693333))
* lead with what cautious buyers look for: fixed prices, no charge for failures, receipts ([6f9856d](https://github.com/balogvn/aimart/commit/6f9856d6ce2fc927faab5d519d47a1c8a0ed6b29))
* link the README to the service's Glama listings ([8f2d688](https://github.com/balogvn/aimart/commit/8f2d6886b5447ce2efbef25a02d390553ab74eb1))
* link the README to the service's Glama listings ([254a8ae](https://github.com/balogvn/aimart/commit/254a8aec219e6839835076520f8b6a7cfb1f9f6e))
* list the new refusals and report notes for callers ([71136ac](https://github.com/balogvn/aimart/commit/71136ace24ef4ffbae92bc1dd473bd197b3a8c8c))
* list the refusals made before the quote, quoting the code's messages ([0965aab](https://github.com/balogvn/aimart/commit/0965aab291f2c389c4371320af97e2f0d4e60498))
* mainnet facilitators, what a payer needs, and switching to mainnet on Modal ([2b55197](https://github.com/balogvn/aimart/commit/2b55197cbad35ca5225d46ff806f32774b3dd7f4))
* **payments:** describe the 402 of a failed settlement, and where MCP puts its receipt ([355e68c](https://github.com/balogvn/aimart/commit/355e68cc7cbff7c9551a8e851154372f8fafaca5))
* **payments:** describe the narrower settle reading, and record what it cannot see ([a64f3e7](https://github.com/balogvn/aimart/commit/a64f3e7767bdb934be2a09aaed72179c92ec980b))
* PDF tables, joins, demand signals, privacy policy ([6f99145](https://github.com/balogvn/aimart/commit/6f991453274456eb9af4e9648293913e3546ed46))
* **pdf:** clarify where the year-header rule came from ([a539beb](https://github.com/balogvn/aimart/commit/a539bebed958e3bf4b5608e9e6f19fcac20f779f))
* **pdf:** say which rule reads a '(continued)' title past the table's edge ([7759739](https://github.com/balogvn/aimart/commit/7759739378e56f2b188e8fa62434290848b0d5cd))
* **privacy:** state where inputs live and when outputs go, as the code does ([056f4e3](https://github.com/balogvn/aimart/commit/056f4e3ff57d77d5c4dc16672375af8088483bd2))
* provisional outputs count toward the budget ([e8f02d0](https://github.com/balogvn/aimart/commit/e8f02d09b3742e134bab08830160034554a96235))
* published text matches the code (retention, joins, PDFs, prices, deploy config) ([e22e4d9](https://github.com/balogvn/aimart/commit/e22e4d95ee9ac3684c7d2a359bd82ffc7e217cf8))
* re-measured capacity after the 1886f60 merge ([4510071](https://github.com/balogvn/aimart/commit/45100719045a2888e2930274f90015f3a4e1ef9e))
* **recipes:** pay AImart Parquet from a Coinbase or Circle wallet in minutes, plus a skill for coding agents ([3a182ce](https://github.com/balogvn/aimart/commit/3a182ce881459094359ebc40be01d7d2751b8326))
* **recipes:** pay from a Coinbase CDP or Circle wallet in minutes ([ab136f7](https://github.com/balogvn/aimart/commit/ab136f79a60fe497ab4e6372b65a00b77d09d866))
* record the per-job memory cap and what it costs ([639a0a8](https://github.com/balogvn/aimart/commit/639a0a874b74d2cfbe7eb8a4a4eae763454fe33e))
* record the release guard's known gaps from its review ([2704d21](https://github.com/balogvn/aimart/commit/2704d21c5ca347b6b1b7da2e044c1476da46e20e))
* record the reverted-release incident and the release guard ([0159c19](https://github.com/balogvn/aimart/commit/0159c19c054f9dda915305cc72e268e22d3540cb))
* the local server caps job memory too; an unpaid form is a price probe ([d099a19](https://github.com/balogvn/aimart/commit/d099a19a816208fa5a15c36f44eba56575921629))
* the README describes the live service ([b5b3f71](https://github.com/balogvn/aimart/commit/b5b3f71035cb4dab493a831659f9ec9569dfdfaa))

## [0.1.4](https://github.com/balogvn/aimart/compare/v0.1.3...v0.1.4) (2026-11-17)


### Bug fixes

* **deps:** Bump the runtime group with 5 updates ([15c2b68](https://github.com/balogvn/aimart/commit/15c2b68069f54c0cdb26d65bdbe13ca404e62952))

## [0.1.3](https://github.com/balogvn/aimart/compare/v0.1.2...v0.1.3) (2026-11-17)


### Bug fixes

* **registry:** restore server.json's mainnet-only networks and hosted remote ([546d9ae](https://github.com/balogvn/aimart/commit/546d9ae3866265d50dd21f76535647cb354a4d28))
* **release:** restore server.json, and stop a release that changes more than versions ([0b0fef8](https://github.com/balogvn/aimart/commit/0b0fef88f06e6d7761ac52c7830c1d6baadf886b))


### Documentation

* record the release guard's known gaps from its review ([2704d21](https://github.com/balogvn/aimart/commit/2704d21c5ca347b6b1b7da2e044c1476da46e20e))
* record the reverted-release incident and the release guard ([0159c19](https://github.com/balogvn/aimart/commit/0159c19c054f9dda915305cc72e268e22d3540cb))

## [0.1.2](https://github.com/balogvn/aimart/compare/v0.1.1...v0.1.2) (2026-11-17)


### Bug fixes

* **api:** log payment_settled only for a settlement that succeeded ([144f6ca](https://github.com/balogvn/aimart/commit/144f6ca49c41f6897c7cc423e2496c40373bda8e))
* **deps:** Bump the runtime group across 1 directory with 7 updates ([ad81faa](https://github.com/balogvn/aimart/commit/ad81faa90d6e8200736fc96de7144a25bc64a547))
* **discovery:** make what catalogs and directories read about the live service true ([83bd64f](https://github.com/balogvn/aimart/commit/83bd64fd68806d69503b33fabe056f4a232e88c7))
* **discovery:** what catalogs read about the service is true and works ([282da79](https://github.com/balogvn/aimart/commit/282da790bf8658912e0e3b2fc91e56bf15ff70d1))
* **docker:** Bump astral-sh/uv from 0.13.0 to 0.13.7 in the docker-base-images group across 1 directory ([0407031](https://github.com/balogvn/aimart/commit/04070312af454bf587c28e59a8212293763cc28d))
* **example:** say why a paid call was refused, in one line, whatever the 402 carries ([4f6ddc8](https://github.com/balogvn/aimart/commit/4f6ddc80e10e3602457412225bce72fe4618738b))
* **mcp:** a failed settlement's receipt names the transaction the facilitator named ([1e2cdf5](https://github.com/balogvn/aimart/commit/1e2cdf5f18e9f946497e173a24cf89c8908366e4))
* **payments:** an 'exact' receipt names the quoted amount, whatever the facilitator states ([63f8ada](https://github.com/balogvn/aimart/commit/63f8ada0d085fef4a68da44f79876701c839c833))
* **payments:** believe a facilitator that settled, however it words its answer ([e1ffbb2](https://github.com/balogvn/aimart/commit/e1ffbb28ef1813fbf7c7ff60b9738393b11b0afe))
* **payments:** log a refusal that names a transaction, and record what is not solved ([d7aa60a](https://github.com/balogvn/aimart/commit/d7aa60a4aea0ea199ae4db7042111fdbd567c9f5))
* **payments:** read every facilitator's settle answer safely, and state exact receipts ([3000bee](https://github.com/balogvn/aimart/commit/3000bee19771f82f4f28567af2a9e8cbab744c4a))
* **payments:** settle without a boolean success only on a real transaction id and no refusal ([5fa2974](https://github.com/balogvn/aimart/commit/5fa2974690a29a6df4eae940d2384bb0971c6536))
* **privacy:** delete expired outputs when the service starts ([4c74ea3](https://github.com/balogvn/aimart/commit/4c74ea3b048da6d40248f7b33ec5d9f3de73235b))
* **privacy:** retention text states when the hosted service deletes expired outputs ([2c51a7d](https://github.com/balogvn/aimart/commit/2c51a7d032b027cd862180fb6a22207fc33940ab))


### Documentation

* **discovery:** where the service is listed, and what each channel needs today ([cc141a7](https://github.com/balogvn/aimart/commit/cc141a7d2b2c06f2fc11c675df277efe9559679a))
* **payments:** describe the 402 of a failed settlement, and where MCP puts its receipt ([355e68c](https://github.com/balogvn/aimart/commit/355e68cc7cbff7c9551a8e851154372f8fafaca5))
* **payments:** describe the narrower settle reading, and record what it cannot see ([a64f3e7](https://github.com/balogvn/aimart/commit/a64f3e7767bdb934be2a09aaed72179c92ec980b))
* the README describes the live service ([b5b3f71](https://github.com/balogvn/aimart/commit/b5b3f71035cb4dab493a831659f9ec9569dfdfaa))

## [0.1.1](https://github.com/balogvn/aimart/compare/v0.1.0...v0.1.1) (2026-11-15)


### Bug fixes

* **deploy:** make the Modal service about four times cheaper to keep awake ([4019a49](https://github.com/balogvn/aimart/commit/4019a49916a613eef4f2ad68f16c84aaacc94ec8))
* **deploy:** reserve a quarter core and 512 MiB on Modal, not Cloud Run's shape ([4310ba3](https://github.com/balogvn/aimart/commit/4310ba3a20f2631685614a2e7b32628bed8ce290))
* **deps:** opentelemetry-api 1.45.2 for CVE-2026-126360 ([8557021](https://github.com/balogvn/aimart/commit/8557021d257c5be8a63a136a81c3a572ca87995b))
* **payments:** a network moves only on an answer; Permit2 kinds are not given Base ([2bd211b](https://github.com/balogvn/aimart/commit/2bd211be24cd8612a7f11afe4a50729d770fe599))
* **payments:** a receipt always states the amount that was settled ([db5c947](https://github.com/balogvn/aimart/commit/db5c947f49b5a605c1d0a1f2dd6e8a06bf6e1b3c))
* **payments:** a receipt always states the amount that was settled ([b9f06aa](https://github.com/balogvn/aimart/commit/b9f06aa70a83ae26451bfb552747a802a786b542))
* **payments:** mainnet defaults are xpay, Primer, then Dexter ([6c58573](https://github.com/balogvn/aimart/commit/6c58573c1b7cbeab0a3f46d219f2ea797836b7c5))
* **payments:** mainnet readiness: working facilitators, and one dead facilitator no longer blocks payments ([7364b5f](https://github.com/balogvn/aimart/commit/7364b5f09fbb794beae8a21442c6c1b3e79978ba))
* **payments:** one facilitator failing GET /supported no longer refuses every paid call ([d6ec20a](https://github.com/balogvn/aimart/commit/d6ec20af7f35e2b7fee8c3be3330eb5ad7b59d8d))
* **release:** pass the Modal token to the called deploy workflow ([f91f35c](https://github.com/balogvn/aimart/commit/f91f35ccfc1c3fc37b053d8b7d2b1dcbf8726bd4))
* **release:** pass the Modal token to the called deploy workflow ([c303037](https://github.com/balogvn/aimart/commit/c303037fe75b845da6c429788f0c7b28510e446e))


### Documentation

* **adr:** amend 0003 with the 2026-11 facilitator survey and the tolerant initialisation ([f4e3ea6](https://github.com/balogvn/aimart/commit/f4e3ea662742465044580aa57696f938b76d0c08))
* mainnet facilitators, what a payer needs, and switching to mainnet on Modal ([2b55197](https://github.com/balogvn/aimart/commit/2b55197cbad35ca5225d46ff806f32774b3dd7f4))

## 0.1.0 (2026-11-11)


### Features

* act on the agent buyer panel: convert at $0.02, quantum off by default ([10e827d](https://github.com/balogvn/aimart/commit/10e827d230678e29b3946ce65f2335255b611648))
* CI/CD, Cloud Run deploy, docs, full test suite; fix review findings ([7f98b51](https://github.com/balogvn/aimart/commit/7f98b510ed71aba1fd1e63443fb3e037c7c12c30))
* **config:** AIMART_WORK_DIR puts each call's temporary files apart from the store ([438e5b7](https://github.com/balogvn/aimart/commit/438e5b762ebd2001dd48781050194791d693a5f1))
* conversion engine, x402 payments, MCP and REST server ([40b6380](https://github.com/balogvn/aimart/commit/40b638096b4ac9768b823b84fd6409d73b5f8f49))
* **deploy:** host on Modal instead of Google Cloud ([8c00ac9](https://github.com/balogvn/aimart/commit/8c00ac93c36d1d122865425f267a369b74625e87))
* **deploy:** Modal is the host; Cloud Run stays with DEPLOY_HOST=cloudrun ([1b620fd](https://github.com/balogvn/aimart/commit/1b620fdca74b091f8fab121aca2e82ff3d3c77db))
* PDF tables, demand signals, multi-file joins, published data retention ([0bf5726](https://github.com/balogvn/aimart/commit/0bf5726bbda0be8d02445216f46b0cb17127673c))
* premium quantum tier and post-quantum provenance ([d909ef1](https://github.com/balogvn/aimart/commit/d909ef12a1c9bc08e3bf49e084af45183e7bca93))


### Bug fixes

* a bodiless upload probe is quoted; evicted GCS cache blobs expire at the TTL ([2ef4ef5](https://github.com/balogvn/aimart/commit/2ef4ef5448a584ae56a338c1db86cafc18b6886f))
* a cancelled MCP settlement deletes the output it withheld ([20dedf5](https://github.com/balogvn/aimart/commit/20dedf5eacbee4de2c3fd2c1aaa35727c0e42f7c))
* answer an unexpected exception with a typed internal_error, never its text ([4aa10eb](https://github.com/balogvn/aimart/commit/4aa10eb69374769317c44070bd6c0c603b3e07fb))
* **api:** refuse an upload whose file part is empty before the quote ([e6a939d](https://github.com/balogvn/aimart/commit/e6a939de736d567cf8166ca910c28e2109c3f0f3))
* **api:** refuse forms past Starlette's limits before the quote, typed ([d0c6f23](https://github.com/balogvn/aimart/commit/d0c6f23ad8511d4c66df73f09ddd554a31049ee7))
* **api:** the app works behind a host that passes no raw_path ([42df3ee](https://github.com/balogvn/aimart/commit/42df3ee097e1e6bef8d084ceffc8cd4a3ea2a9bd))
* **artifacts:** a local output lives until its expires_at; a non-ASCII link signature is a 404 ([3dd8e96](https://github.com/balogvn/aimart/commit/3dd8e96444f41e3483bab755bad7a3528d1a525e))
* check the upload form before quoting it ([2d1edc5](https://github.com/balogvn/aimart/commit/2d1edc57accf1679600ea501e66fd3762d7f9a6c))
* committing a settled call's outputs never fails the call ([34c7b78](https://github.com/balogvn/aimart/commit/34c7b788ce3af104db950d43b5eeb828685fb9d8))
* **config:** a setting pasted with a line break is read without it ([0524c41](https://github.com/balogvn/aimart/commit/0524c41247c3eedf68704c760b451ef7b3c4e027))
* **config:** max_decompressed_bytes is 512 MB again, so a workbook's small sheet converts ([ffc7379](https://github.com/balogvn/aimart/commit/ffc73799b1d9dff7e12e364ace9f75e5d7dc8fb6))
* **convert:** a column declared string keeps its text ([4ec6495](https://github.com/balogvn/aimart/commit/4ec64959c6b12e852b3a458b62d1958faa074547))
* **convert:** a compressed file inside a zip or a gzip is unpacked, not read as text ([edfeeb8](https://github.com/balogvn/aimart/commit/edfeeb8707570d3d1142b600b4c6aa79c40b7bb8))
* **convert:** a decimal cast that would round is a counted reject ([9d921ec](https://github.com/balogvn/aimart/commit/9d921eca41ebe05f83874df1f3b8bcb815e66ae2))
* **convert:** a decimal read from an inferred number keeps its nulls and notes ([3e60862](https://github.com/balogvn/aimart/commit/3e608627ba2107c6fcfb7e3a454f76136c3d7d20))
* **convert:** a number cast to bool must be 0 or 1 ([3f39784](https://github.com/balogvn/aimart/commit/3f39784457d4b14af8dc73054f2421d8ee0a643b))
* **convert:** an option a file's format never reads is not refused before the quote ([5ecb6ac](https://github.com/balogvn/aimart/commit/5ecb6ac35ca127db529879e370fd062803e743f1))
* **convert:** expected_schema over a table with no rows or no values is not a 500 ([0efa41c](https://github.com/balogvn/aimart/commit/0efa41c6b0ec172121f434de80c4e479fcfe37fc))
* **convert:** say what a typed timestamp cast assumed about zones ([9c8fb71](https://github.com/balogvn/aimart/commit/9c8fb71130e2cb8ed2466c92bd23beaef7b80f9f))
* **convert:** say when a timestamptz cast assumed UTC for naive values ([6ed357d](https://github.com/balogvn/aimart/commit/6ed357d3c224546e1b2cc3c2194b77dd7f0eb991))
* copy an upload to disk only once it holds a job slot ([5f984a5](https://github.com/balogvn/aimart/commit/5f984a581e24245aefcdb69f8e7d23ee70ef4cba))
* **csv:** a read_csv error names no server path ([d1d477f](https://github.com/balogvn/aimart/commit/d1d477f16a0adaa83d35b2c46ac83e37c1830450))
* delete withheld outputs; quote only served, valid calls ([77a3ff2](https://github.com/balogvn/aimart/commit/77a3ff2e0dc9d24f391af0dce3fbc392a1194e0d))
* **delimited:** skip the blank lines the sniffer skipped before the header ([969e070](https://github.com/balogvn/aimart/commit/969e07045e9bb1d44879df6f35dda983232919da))
* **deploy:** accept cross-project secret paths; print every variable in the gh block ([933af4c](https://github.com/balogvn/aimart/commit/933af4c74ba456e990b2d00d2424e393f9b30af4))
* **deploy:** Cloud Run's request timeout is the 300 s payment window ([839fe74](https://github.com/balogvn/aimart/commit/839fe74a5ec8848d9f1f30404504fa8cf87df7b3))
* **deploy:** first Modal deploy: client 1.6.3, pasted line breaks, clear token errors ([2b554c5](https://github.com/balogvn/aimart/commit/2b554c55bfdbb9f4b73e105bfcbfaaf687cfff4d))
* **deploy:** Modal client 1.6.3, and the deploy says what is wrong with its inputs ([a7806d5](https://github.com/balogvn/aimart/commit/a7806d541a9ae8bee5f3476665bcf04127fb8ed9))
* **deploy:** pass AIMART_JOB_MEMORY_LIMIT_MB from a GitHub variable ([39100b3](https://github.com/balogvn/aimart/commit/39100b325f29d0ee896b129d09222135c34d83cc))
* **deploy:** selftest before the address check; a failed deploy prints the app's log ([584da4f](https://github.com/balogvn/aimart/commit/584da4f43829778b8785b9c076ca8a8c65a3a417))
* **deps:** certifi 2026.10.23 and pyasn1 0.6.5 for known advisories ([4e89d56](https://github.com/balogvn/aimart/commit/4e89d5667d284828d1040ceb7608f444b8069dc6))
* **detect:** a PDF with a BOM or junk before its header is a PDF, not CSV ([21ec054](https://github.com/balogvn/aimart/commit/21ec05409247d8152f303461ca621fd22a8653a1))
* **docker:** python 3.13.18 base and zlib1g from trixie-security for known CVEs ([9a88543](https://github.com/balogvn/aimart/commit/9a885435feca8f0d239f0628477b1996372bd2c2))
* **engine:** DuckDB out of memory while converting is an unpaid 413 ([cefdd1f](https://github.com/balogvn/aimart/commit/cefdd1f973b4b0c2425efbbb5da24b88ff08d25a))
* **engine:** refuse impossible convert options in the schema; report columns by position ([b11f34c](https://github.com/balogvn/aimart/commit/b11f34c39337caaf064fbfde8958437a84da3cb6))
* **errors:** one InternalError for the isolated job and the REST and MCP backstops ([d954fba](https://github.com/balogvn/aimart/commit/d954fba7d8dc051e061d92f579d8ffa3c000ee2c))
* **errors:** one path-stripping helper for every message built from exception text ([898f24a](https://github.com/balogvn/aimart/commit/898f24a1abf9e061ef2a9caf77e4e127a1ed607a))
* **infer:** a zone name no longer shifts the naive values after it ([2b5ede7](https://github.com/balogvn/aimart/commit/2b5ede73b60d5448671bcc7e4a425de269620026))
* **infer:** an expected_schema cast decides the number convention per column ([9f1319e](https://github.com/balogvn/aimart/commit/9f1319e98da303d13b4f6c3db70ff788a2b4563e))
* **infer:** decide the decimal convention per file before the delimiter ([740ddae](https://github.com/balogvn/aimart/commit/740ddae6ba27175354c9ce69572b1919d8f04435))
* **infer:** never charge for numbers or times read in the wrong convention ([91d4afa](https://github.com/balogvn/aimart/commit/91d4afa4088aef6d10251821ec81c35cbed8bda5))
* **infer:** only one-sided evidence overrides the dialect's decimal convention ([c5237d3](https://github.com/balogvn/aimart/commit/c5237d339901ee149e2f2600ff0501795f70b596))
* **infer:** only proof from the file's other columns overrides the dialect's decimal convention ([6984bd9](https://github.com/balogvn/aimart/commit/6984bd93df3613759a95faa4944329bf1a17e61f))
* **infer:** read only unambiguous zones; never let ICU guess an abbreviation ([e8375af](https://github.com/balogvn/aimart/commit/e8375af21db4ce2a70e8a684893093975c935d92))
* **infer:** read the US zones in POSIX form (EST5EDT) as the IANA names they are ([57c8f90](https://github.com/balogvn/aimart/commit/57c8f9023b4a66b68addb5c7621a45b1d98a7352))
* **infer:** report what expected_schema casts rejected and assumed ([57041ed](https://github.com/balogvn/aimart/commit/57041eddceb371060e8f0357778954b527dbed67))
* **infer:** test null and bool tokens with list_contains, not IN lists ([4447bd6](https://github.com/balogvn/aimart/commit/4447bd6e996357892be717a9b2745a251d97676b))
* **inspect:** a range Python cannot hold is unknown, not a 500 ([d77da36](https://github.com/balogvn/aimart/commit/d77da36086ea57345f69b7a419a886b217785c9d))
* **isolate:** cap each isolated job's memory with an RSS watchdog ([9bdf17b](https://github.com/balogvn/aimart/commit/9bdf17b97533b37060b81770ac62dcfafd2fbe82))
* **isolate:** default the job memory cap to the configured setting ([88e1804](https://github.com/balogvn/aimart/commit/88e18040f55c05f4aead3cda96a936907011badd))
* **isolate:** the job cap counts its temporary files; crash logs carry no exception text ([17d08a9](https://github.com/balogvn/aimart/commit/17d08a9769fd7744a7701ee386a497c639354c68))
* **json:** a forced 'utf-8' is checked to the end, not cut by DuckDB's lenient pass ([ea2eeba](https://github.com/balogvn/aimart/commit/ea2eeba8733a17608cbf5566df4b3b7cb485c9b6))
* **json:** bytes that are not the UTF-8 options.encoding names are an unpaid 422 ([d4492e6](https://github.com/balogvn/aimart/commit/d4492e695dafa392c611c9f66e39164ba4127434))
* **json:** keep nested keys that differ only by letter case ([ebfef59](https://github.com/balogvn/aimart/commit/ebfef591f200a2d46eeaff0baa908f79641d5e27))
* **json:** rename case-variant keys only where DuckDB reads a STRUCT ([48c7021](https://github.com/balogvn/aimart/commit/48c702127ecd99d10da417b1bca7b4d1070d3c5f))
* **limits:** a workbook's XML has its own 512 MB cap; streams are capped at 256 MB again ([0c4cd16](https://github.com/balogvn/aimart/commit/0c4cd1613580fe2778760c2f5b6ef02d808be6c6))
* **mcp:** an undeclared filename is let through, as it names the input only ([6db5354](https://github.com/balogvn/aimart/commit/6db53540a879c6f685c433895a4425e1c83d2753))
* **mcp:** convert_to_parquet takes an artifact_id; hints name only a surface's inputs ([7ef77b4](https://github.com/balogvn/aimart/commit/7ef77b4ef655e9c222907995d81df7abdea2f826))
* **mcp:** refuse an argument a paid tool does not declare, before the quote ([5611f5c](https://github.com/balogvn/aimart/commit/5611f5ce5294c227b5b820de10166623bc8b249a))
* never charge for a dead artifact; delete expired GCS blobs; cap call inputs ([9a6e6bf](https://github.com/balogvn/aimart/commit/9a6e6bf00f872be9fa79c62a7f84cdd2249c56dd))
* never evict what a call is reading, a fresh output, or an unsettled one ([aa2cd57](https://github.com/balogvn/aimart/commit/aa2cd572e250e749ce803b65259c3011c8f00dca))
* **payments:** a paid REST response whose client has disconnected is not settled ([d83c738](https://github.com/balogvn/aimart/commit/d83c738791d8c7ac9f9eeb7c87cee35ce5c2a5a8))
* **payments:** MCP answers a facilitator outage with the typed payments_unavailable ([a2ff25c](https://github.com/balogvn/aimart/commit/a2ff25cbd2e5c62b8e3178919dbe74bc67a00beb))
* **pdf:** a different table's header atop the next page is no spilled row ([a84df39](https://github.com/balogvn/aimart/commit/a84df3986ca09d84d69f0acf6e32d47579413fbb))
* **pdf:** a new table's header atop the next page is never a running title ([9f2c992](https://github.com/balogvn/aimart/commit/9f2c992d0107e5d942f56630d37af52ef746225b))
* **pdf:** a running page title above a continuation page is a caption ([680cdb7](https://github.com/balogvn/aimart/commit/680cdb75afc55272cfee19b6af365c0d7d38c1af))
* **pdf:** a spilled row ends at the next table's header; rows it cannot place are split off ([9fac58d](https://github.com/balogvn/aimart/commit/9fac58d00a4872156618e67769724ca9a30eb425))
* **pdf:** a wide '(continued)' title on continuation pages no longer splits the table ([455af12](https://github.com/balogvn/aimart/commit/455af12eb6c226e3367714aa484dea221c201d71))
* **pdf:** bound form XObject recursion and page count; never leak the PDF's file ([3bb0aeb](https://github.com/balogvn/aimart/commit/3bb0aeb66f8ba49f00970fc1a712ccb191749fdd))
* **pdf:** bound hostile PDFs and fix header, fallback and continuation errors ([46954d7](https://github.com/balogvn/aimart/commit/46954d7fb5320fa48c6b718e87832b458889d04a))
* **pdf:** charge the table search to the page and document budget ([a955147](https://github.com/balogvn/aimart/commit/a955147d02a489fb7cca45863d07169e093e3796))
* **pdf:** keep a blank-corner header and year headers; search borderless tables only when no ruled one ([7f91ab2](https://github.com/balogvn/aimart/commit/7f91ab236984ca729a1fd2045c7a5718f3a349e8))
* **pdf:** keep every row of a borderless table: no data row as header, titled and spilled pages ([6b5a217](https://github.com/balogvn/aimart/commit/6b5a21740f4f2895b4049045ae911d12c4467000))
* **pdf:** merge a page under a line only on evidence that it is no header ([d4d0ad0](https://github.com/balogvn/aimart/commit/d4d0ad0a5563aa5e28e4e2122b5270cd5e1bb698))
* **pdf:** never take a new table's header on the next page as body or a title as data ([9e46d7e](https://github.com/balogvn/aimart/commit/9e46d7e81c444b86e33ed28f123509a3ee3dd77f))
* **pdf:** only 'continued', page 1's line or a page label tie a title to the table ([d13688e](https://github.com/balogvn/aimart/commit/d13688e70bccf4c0d70bac4e6c74928743ddbba7))
* **pdf:** only a first row naming something is a header printed on every page ([0fe6546](https://github.com/balogvn/aimart/commit/0fe6546273ede6bb31aba9cbc621fa525619080a))
* **pdf:** pick the header by the columns it names; merge a one-row spill ([c47908c](https://github.com/balogvn/aimart/commit/c47908c9bc4b1c5eb146cb895951df83d2a596bc))
* **pdf:** say borderless tables are read only when no page has a ruled one ([c4be891](https://github.com/balogvn/aimart/commit/c4be89155c00e4138f0907273bca497bc303f51a))
* **pdf:** stop path-by-path walks over shared objects ([354b5c9](https://github.com/balogvn/aimart/commit/354b5c94545f1216649845263e9bd7fd4b7aa602))
* **readers:** a gzip of text that is not UTF-8 is counted to its end before it is transcoded ([d53a339](https://github.com/balogvn/aimart/commit/d53a33962350e75af0886ef8c80f078b626d4a09))
* **readers:** messages from gzip, zip, workbook, SPSS/Stata/SAS, JSON and download errors carry no path ([8f7b3a5](https://github.com/balogvn/aimart/commit/8f7b3a5b386dea8051d211f8d7ff0477190967d0))
* **readers:** text is read as text whatever its name, not inflated by '.gz' ([f3231a2](https://github.com/balogvn/aimart/commit/f3231a2fca290f7844b7e4f4b99c95f388a4ecf7))
* refuse inline bytes that cannot be Parquet before quoting inspect, preview, query ([5d70cf8](https://github.com/balogvn/aimart/commit/5d70cf8a99294f11b49b6476de234e5c0a861c2a))
* refuse requests that can only fail before the price quote ([8a066c7](https://github.com/balogvn/aimart/commit/8a066c72e647b09358948c1166acb6ad50c9a42d))
* refuse undecodable base64, unreadable JSON and overlong encodings before the quote ([e4ded90](https://github.com/balogvn/aimart/commit/e4ded905891455abd5d77e25c126d127d0a72b92))
* **safety:** a later gzip member's header DuckDB cannot hold is unpacked by Python ([3298e73](https://github.com/balogvn/aimart/commit/3298e7319d320622b10aa8795fcbaf492b634944))
* **safety:** a stream that cannot be inflated is a typed 422, not a bare 500 ([faaeaed](https://github.com/balogvn/aimart/commit/faaeaed1a1bc5ed9531863a8950c475f2c5d3d63))
* **safety:** DuckDB reads a gzip of one member; any other gzip is unpacked as at d83c738 ([02fc740](https://github.com/balogvn/aimart/commit/02fc740e0da857d9a1320d63159101f9076b8672))
* **service:** a convert's input is on the job's disk once ([7940b8b](https://github.com/balogvn/aimart/commit/7940b8b68327960b8b4fd50b591b1080d082f2e7))
* **service:** a queued call gives up after queue_wait_s, inside the payment window ([42194d5](https://github.com/balogvn/aimart/commit/42194d53b245aaf07536f82c0d5b1fe4c7c9acca))
* **service:** a queued call waits as long as its payment window leaves it ([b6218c8](https://github.com/balogvn/aimart/commit/b6218c8a2347a7098a34f8110632425a2acd25ce))
* **service:** refuse an option only for the format the engine will read the input as ([2f4cd43](https://github.com/balogvn/aimart/commit/2f4cd43c41b8fcb532178d60d54df241b3962ec4))
* **sources:** a data: URL with any base64 parameter is decoded ([8eff627](https://github.com/balogvn/aimart/commit/8eff6270e6bdc8001df412dec947af7ef8706ff1))
* **sources:** a URL with a space is fetched as a browser sends it ([417926c](https://github.com/balogvn/aimart/commit/417926c0f621744a9848bb4420d7979408e5a9ba))
* **sources:** all of a call's URL downloads share one fetch_timeout_s ([86a78c5](https://github.com/balogvn/aimart/commit/86a78c531f926836a1188b4dc00d038db6c7e929))
* **sources:** decode content_base64 exactly, or refuse it before the quote ([a6a8ab6](https://github.com/balogvn/aimart/commit/a6a8ab60dbe7602c0d9380cb5b275703a6e3ba65))
* **sources:** follow a Location's tab as WHATWG does; a space in userinfo is no host problem ([163dd23](https://github.com/balogvn/aimart/commit/163dd233fa21c9e4dccb0e54e2c326af7f0a36a2))
* **sources:** only time spent downloading counts against fetch_timeout_s ([001856f](https://github.com/balogvn/aimart/commit/001856f79224cc1e4c89f8785bccdebda5637925))
* **sources:** refuse URLs that can never be fetched with url_not_allowed ([8ac1a6e](https://github.com/balogvn/aimart/commit/8ac1a6efda87232639de706fe15bfbeec6cd493c))
* **tabular:** bound preview decode and nested results, type unregistrable inputs ([bc36832](https://github.com/balogvn/aimart/commit/bc368322152aba55bc1a6cba9f49eeb2b05f1d8c))
* **tabular:** cap preview batches that hold text; cover render fallbacks ([683a64b](https://github.com/balogvn/aimart/commit/683a64b4269d72dc3455e89f789f6a4bfb8b77a5))
* **tabular:** keep the Arrow scan for column chunks DuckDB reads whole ([1a0d29b](https://github.com/balogvn/aimart/commit/1a0d29b13192c3a2cbb17368be895325797b2d15))
* **tabular:** positional rows, bounded result memory, typed non-Parquet errors ([66a500e](https://github.com/balogvn/aimart/commit/66a500e53a867029e640035d1ae684e34650c0d3))
* **tabular:** scan query inputs with DuckDB's Parquet reader; cut long map keys ([18e2e21](https://github.com/balogvn/aimart/commit/18e2e210ceacce0ebe59acb9d2924cc6197e2f25))
* **tabular:** type Arrow errors from a query; no server path in preview errors ([5f69ab5](https://github.com/balogvn/aimart/commit/5f69ab5275271b13e64f1fdae8bf7bc34865d736))
* **text:** a decompressed stream is deleted once its UTF-8 copy is written ([65183f0](https://github.com/balogvn/aimart/commit/65183f08dc607f152149edc4be2526eb5d361fa9))
* **text:** an encoding name with a NUL is a typed 400 before the quote ([a29857c](https://github.com/balogvn/aimart/commit/a29857caec823ad1be90db9b96c3de96bf9b7210))
* **text:** keep 3.12's reason when a forced utf-16/utf-32 file has no BOM ([9123a65](https://github.com/balogvn/aimart/commit/9123a6553f9d71af75d235007cda7d4935d6c298))
* the query sandbox no longer reveals the server's home directory ([6a0851f](https://github.com/balogvn/aimart/commit/6a0851f7b7e8ff48f16a401a3108482d572deb54))
* track a paid call's outputs only when there is a store to settle them in ([f6f5e2b](https://github.com/balogvn/aimart/commit/f6f5e2bd11be744ca37c9ad2eecbfdb41218ca50))
* wire the review fixes together across areas ([e8d228e](https://github.com/balogvn/aimart/commit/e8d228e78210f6ee79102a0cc2340e3433f4854d))


### Performance

* **infer:** compute each column's cleaned text once in the statistics queries ([d2cba78](https://github.com/balogvn/aimart/commit/d2cba786c2e71a73aa00692359de3fcd0dc2c263))
* **json:** match record keys to columns without a second structure pass ([2c5bb62](https://github.com/balogvn/aimart/commit/2c5bb62778ea141495668562800ab6bcb7fc8c62))
* keep a CSV's text off the RAM disk (1886f60), with its fixes ([d5a3598](https://github.com/balogvn/aimart/commit/d5a35984187db4963396938b9247e371aafbb128))
* keep a CSV's text off the RAM disk /tmp ([1886f60](https://github.com/balogvn/aimart/commit/1886f606bc3001a77c1c10e213e1dea307305b10))
* keep CSV conversion memory flat as files grow ([0233294](https://github.com/balogvn/aimart/commit/023329485322de8c2f4bd552e8bcdd47f77adf16))


### Documentation

* **agents:** a test that encoded the bug is updated with its reason, never loosened ([bebfe33](https://github.com/balogvn/aimart/commit/bebfe334216d3ca9e640fe3db0b3e646b0bef145))
* **agents:** fold the review fixes into the code map and guarded bug classes ([725e95a](https://github.com/balogvn/aimart/commit/725e95a2d76c852f8d391d1eaf47ce76c967418c))
* **agents:** known gaps left after the CSV follow-up ([89a5331](https://github.com/balogvn/aimart/commit/89a5331b65ae86aa1411daa61debe8a821fc9d5b))
* **agents:** the readers name DuckDB's compression, gzip header limit, count_if and decode guards ([0a0f26d](https://github.com/balogvn/aimart/commit/0a0f26d508b5030dae4e0fb7c52b90dbf3145b6c))
* an oversized content_base64 meets the 16 MB body limit first ([b85a5f0](https://github.com/balogvn/aimart/commit/b85a5f0fbc3bfba23f1a9d9641a50216d9ab7aae))
* bring security, payments and ADR 0007 up to the merged fixes ([b58b8b2](https://github.com/balogvn/aimart/commit/b58b8b28e4d537942f857dbd16f376cf6c99d19d))
* CSV size limits from measurements at the merged head ([b85b403](https://github.com/balogvn/aimart/commit/b85b403afb04c15337af5efa5dc9b2ada6b4afae))
* describe the merged data fixes (decimal ties, unread zones, PDF page tops) ([0c47ada](https://github.com/balogvn/aimart/commit/0c47adac532248ca753488980fe1600a98984608))
* describe the merged validate and isolate fixes as the code behaves ([7b95c67](https://github.com/balogvn/aimart/commit/7b95c675e960bf1899b84978d4bec2e5f90e29cd))
* **discovery:** /llms.txt says which inputs each MCP tool takes ([ae66ce8](https://github.com/balogvn/aimart/commit/ae66ce8c4a74c90978fbb87ba68a3f9d44e4a6cc))
* expires_at is when an artifact becomes unreachable, not when it is deleted ([e46be9d](https://github.com/balogvn/aimart/commit/e46be9df7f6036693c80535155c41a6c05516bc8))
* **infer:** record the column-level convention and the no-rounding rule ([3859c84](https://github.com/balogvn/aimart/commit/3859c847112ec8c17e9da080389e7cdced64396b))
* joined tables take a Parquet url; quantum serving needs the switch too ([8197c71](https://github.com/balogvn/aimart/commit/8197c71778fed85d944eb961939f1565500ea138))
* list the new refusals and report notes for callers ([71136ac](https://github.com/balogvn/aimart/commit/71136ace24ef4ffbae92bc1dd473bd197b3a8c8c))
* list the refusals made before the quote, quoting the code's messages ([0965aab](https://github.com/balogvn/aimart/commit/0965aab291f2c389c4371320af97e2f0d4e60498))
* PDF tables, joins, demand signals, privacy policy ([6f99145](https://github.com/balogvn/aimart/commit/6f991453274456eb9af4e9648293913e3546ed46))
* **pdf:** clarify where the year-header rule came from ([a539beb](https://github.com/balogvn/aimart/commit/a539bebed958e3bf4b5608e9e6f19fcac20f779f))
* **pdf:** say which rule reads a '(continued)' title past the table's edge ([7759739](https://github.com/balogvn/aimart/commit/7759739378e56f2b188e8fa62434290848b0d5cd))
* **privacy:** state where inputs live and when outputs go, as the code does ([056f4e3](https://github.com/balogvn/aimart/commit/056f4e3ff57d77d5c4dc16672375af8088483bd2))
* provisional outputs count toward the budget ([e8f02d0](https://github.com/balogvn/aimart/commit/e8f02d09b3742e134bab08830160034554a96235))
* published text matches the code (retention, joins, PDFs, prices, deploy config) ([e22e4d9](https://github.com/balogvn/aimart/commit/e22e4d95ee9ac3684c7d2a359bd82ffc7e217cf8))
* re-measured capacity after the 1886f60 merge ([4510071](https://github.com/balogvn/aimart/commit/45100719045a2888e2930274f90015f3a4e1ef9e))
* record the per-job memory cap and what it costs ([639a0a8](https://github.com/balogvn/aimart/commit/639a0a874b74d2cfbe7eb8a4a4eae763454fe33e))
* the local server caps job memory too; an unpaid form is a price probe ([d099a19](https://github.com/balogvn/aimart/commit/d099a19a816208fa5a15c36f44eba56575921629))

## Changelog

Release notes are generated by release-please from Conventional Commit messages. Do not edit by hand.
