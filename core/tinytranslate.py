"""Optional on-device subtitle drafts using the single-thread TinyTranslate web build."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from core import distribution, offline, verified_download as downloads
from core.config import user_cache_dir
from core.js_runtime import find_deno
from core.storage import cache_root
from core.subtitle_translate import Draft

PIN = "7a5531ca12c0712394664dd7dc9f94d888c9a6c5"
PROJECT = "https://github.com/dkaraush/tinytranslate"
_ASSETS = {
    "web/tinytranslate.wasm": (573742, "5a2e29b465efa84a70d56aac423413a29eae94b0792b2686c248ba5b80af645b"),
    "models/af.ttpack.gz": (3378230, "1c50c538eddd7b4c65b4554a7021914dff49c637142275e00a3911eca68a3d5b"),
    "models/af_in.ttpack.gz": (7003444, "40ee684b69312e636ed3ce9d5bdcdd01dfe4371833c9017ac1e3773be3280986"),
    "models/af_out.ttpack.gz": (7457792, "6a2e733fb192cb4989a45cb5edd88532b7a2e920e49bf6969f3b47d9b6aeb5f0"),
    "models/am.ttpack.gz": (3388488, "4758b0c39741501a1c7dacb9a59120328aeca32132e7bcd8c718934836cfc2a2"),
    "models/am_in.ttpack.gz": (7004920, "d45f91f8e6c15731ab5a89c11b9ef515556937533862a8e9bd56bce5a5abdc8f"),
    "models/am_out.ttpack.gz": (7455979, "4d72018c0c03907c9d27152800a613f1169dc8164b799cf51903bcaa6ddab6d4"),
    "models/ar.ttpack.gz": (3380796, "cc9a611be7574da3d8ea77ca47356e18e5be64ace3e485109c7b9d350c00bf50"),
    "models/ar_in.ttpack.gz": (7006533, "b89ac1b625ec7430fa3131a6201799781b54f1763f7038e4132795b7c339b0d9"),
    "models/ar_out.ttpack.gz": (7463199, "f7e268cd55887c34f28c1a1d0499a204df5459240d51ac75a5e34ee1f1965698"),
    "models/as.ttpack.gz": (3391238, "7da90deea06fe5b78350e9b0ffc7ffd50a769565c17b4fa63ccd5b5fc5656564"),
    "models/as_in.ttpack.gz": (6992767, "1b79f38c1d9dd6105ea7ec0ba3402451828b472dc9a9427a4954e20128aa3bd4"),
    "models/as_out.ttpack.gz": (7397627, "b1fbc604f98202751ba21c7f5a693cf4e6754ce38ff1b217c50f4f32c7ab96f6"),
    "models/az.ttpack.gz": (3396273, "400d1ef90cdc623fa989a5a81300ecc830772e0e5fd283988df0271720e95354"),
    "models/az_in.ttpack.gz": (7009167, "561a0b9bd42479a452adb69fabac2b7967d6ccba9d175944265a4c00a0e6700b"),
    "models/az_out.ttpack.gz": (7399683, "206e20e7b2924572e62a1701d49f33358919074a25bddd0096b4b6f7348ee656"),
    "models/ba.ttpack.gz": (3404025, "ab005f8663124d90972b4a7db58674a55fb0b3cc7e66db2680a410ad2fb2d3e7"),
    "models/ba_in.ttpack.gz": (6998651, "0eaf483952507d9533269fe121c4b6b6b58a714156112930e6837a6c4fcde3f3"),
    "models/ba_out.ttpack.gz": (7395407, "c619fd6ad676ec0a755cb5b5a9a7d6c5b7aabdabd9a2e402b402c4fd19a2e0fa"),
    "models/be.ttpack.gz": (3406675, "40205a7bd3dfda0dc465d2e8883511f086be54678ede862d0f801095a6c0c670"),
    "models/be_in.ttpack.gz": (7012569, "4df7a4d19500bb6c18b8dd595888fc0113bb8d177865fec8a36974386139aeb6"),
    "models/be_out.ttpack.gz": (7441474, "e005e852873f80600f1256f646da0a04c187052e800a67c48693cd847eb4e02b"),
    "models/bg.ttpack.gz": (3399875, "467aea97c582e6f32a8dcbd4adaef519fb67eab1ea4289e26d10095a04b4985a"),
    "models/bg_in.ttpack.gz": (7016825, "acc4b5c47ee2b31615354474b07995e04a646659f1d76ce8c379d9623bb3aacd"),
    "models/bg_out.ttpack.gz": (7441896, "359bd5fc2e436741e71cd49676db41a17cd1cda920141c4b35cca5f73b680c3d"),
    "models/bn.ttpack.gz": (3404511, "9a2ab8b8b098c437137695c212310b174f2e0b12503e8434d9654b40789f6fd3"),
    "models/bn_in.ttpack.gz": (7002511, "fbdc73ad1d0bc8ef418fbf0f6adcbb151004c21e2bb39b541bca48c1e1c72d00"),
    "models/bn_out.ttpack.gz": (7400232, "52a924b26525ec59e918bdb158eab3b770c963068543bcff5092c4fdd3955425"),
    "models/bs.ttpack.gz": (3387367, "165de2d47c04a54f33f694538926e19e04f37b0a6faaf129a378b60fc6c55bbb"),
    "models/bs_in.ttpack.gz": (7009348, "8e8a821a35917a56a87cea59b4b5c10fa88a4ec8cac5c2c3e3fcf272b556fa0f"),
    "models/bs_out.ttpack.gz": (7440872, "477cd7b4eec8fb10b460a12006c1f9d846b4e6d5b6c748c9d411a062b29e7cda"),
    "models/ca.ttpack.gz": (3379207, "287e03a5e920c326419c2357aecd08d9a9e59bc0080e4f597f6985dd9c5c1647"),
    "models/ca_in.ttpack.gz": (7015160, "fbaecd83a18c0d1d6c02f5c612608d3aa04583ba746bcec339d9e3d0961a9fa2"),
    "models/ca_out.ttpack.gz": (7456974, "696c7ff6806d1282d4499a3de29d5d16f4f67c838805bd2b24edbc5186dac9ec"),
    "models/core.ttpack.gz": (25417297, "3c018c6c600e34404f85a8b31a82ffb93d2373e8672c84a063d5e667d8221d07"),
    "models/cs.ttpack.gz": (3387294, "bcd72682fa74ff3623d0331082a8ffd410b4f3bcc6311bf99c54aa4ef36d802d"),
    "models/cs_in.ttpack.gz": (7015393, "21e090e326992b98cd0e0f724da715da2cf4e3b7361b104c1bed3ec6f3f07f54"),
    "models/cs_out.ttpack.gz": (7442849, "f5be1179af35600a2128b167ffcc7767275bd2b240db4359a86844c05a3dbd1b"),
    "models/cy.ttpack.gz": (3378920, "b4c0eb832beef3cca41f200097d1924b78a56cf058801cfff5da26cb226de219"),
    "models/cy_in.ttpack.gz": (6991859, "365905adbc968553cc255d356671857096557496c3752000b181f8adb2fa1375"),
    "models/cy_out.ttpack.gz": (7419051, "1751808f6663a00422b29c269b28e2c5a13ef3b9638563b15316ed9466048027"),
    "models/da.ttpack.gz": (3382438, "0f1bb9b0743de5274a4189578d3c1e112eb4df74fc8a68b137ad550f033f5c39"),
    "models/da_in.ttpack.gz": (7010287, "b6f80fc607b5b578665c3119bd0e8f1be8ad934aa08409e53d2fa1ef88e29466"),
    "models/da_out.ttpack.gz": (7458005, "180c7895fede420ef9cce4dfdbe364a711b78cb53ed5e4c423269f600097e4c1"),
    "models/de.ttpack.gz": (3385888, "68eef2d582ccda8de1e628a70341afa9b4f3164cdb4e9a030777db12d2acc314"),
    "models/de_in.ttpack.gz": (7011897, "4f48f06a4c7837744f7138bdf11f5dba9421872f9c4db6f3e2fd5182250aa809"),
    "models/de_out.ttpack.gz": (7467510, "61d46dd41b4a443708633ed8f0a98885baa07f71eb721233244b6712c3848e65"),
    "models/el.ttpack.gz": (3399769, "afab1422ae925dc341cd7aba26d6d59d418ad3fb642897eb7e32850c6231e60f"),
    "models/el_in.ttpack.gz": (7019115, "a2bba6b0cf6e8f903b8a7665c38232a59976c0fbad6853e249006b8f1f3b6ceb"),
    "models/el_out.ttpack.gz": (7450839, "159e499042ca73ee93d88c4abe5d27c863deab6617a77dd109156a96259b9fb1"),
    "models/en.ttpack.gz": (3379341, "86a555b72fd433fd9e113449ac5d7ba07de886238d8c4177b2783f7f8fbda34b"),
    "models/en_in.ttpack.gz": (7045355, "3fa24794a4f2da8e5e7b62ca816a629f4e8b86a402beae0d3a28f9256f1761f7"),
    "models/en_out.ttpack.gz": (7479962, "ef7520183495692863a3308e9a60d87630ba10479b420b2e8e224f07fa6fc9a2"),
    "models/es.ttpack.gz": (3374850, "f70a1fdab9269e613a24d3497c784671155c555f718b6a57206e2c78bdbd78d1"),
    "models/es_in.ttpack.gz": (7002879, "fc67ac6ea9dcd2037421dc1cbf829be44cce06edd73c5900c8cbbfbc026b2687"),
    "models/es_out.ttpack.gz": (7457022, "d042d2482d58e3affbfd95600bf3fa679aea2796a3c0d3995ae6c4dfcf2d2d4f"),
    "models/et.ttpack.gz": (3384703, "7fb2235740e1cb35eba22308d46aca6cceae69322c6d0d4f382ccbbaf3e59f14"),
    "models/et_in.ttpack.gz": (7004381, "991058982800ea834419dda230ce8b91f125e6dd9d015c8ec94405727586d9ae"),
    "models/et_out.ttpack.gz": (7453188, "f91927978f70c690669859085b9c19c7a006095856d0020debef326dfbeca682"),
    "models/fa.ttpack.gz": (3387800, "4e54fa25064250fa130e72dd50092dc7fd685c1a941d633e08ba73c29dac1806"),
    "models/fa_in.ttpack.gz": (6999241, "7ada47eaf618a31552e59e5da13bacd062d81ac8d7248aad0fb1d2b242bdfdbc"),
    "models/fa_out.ttpack.gz": (7398815, "342e7459ba4874ecfcc1be6ae39996a9db6c68c2f37cde3c962f463d2a6dd28e"),
    "models/fi.ttpack.gz": (3385707, "0aa6af4b1b408a2292d6a99c27b9a8a74c158537d9ccc9ca4b1f7cb0f9e653b2"),
    "models/fi_in.ttpack.gz": (7011030, "cab8820cfcbf34858a16458039a0bd4167b7901625703b7f8b479dbd9fa728a2"),
    "models/fi_out.ttpack.gz": (7457436, "84edc33e31bc9acfd249bf62c22704d6e0f082ef06a5616501f04cd1c8aac8d1"),
    "models/fr.ttpack.gz": (3375121, "d6d61bb1ebdac4e68388a63154cd3b838e0a003a595183e75dfc4760f6fbd66b"),
    "models/fr_in.ttpack.gz": (7010033, "df9a2333679ee259b55b17a6c3b870a6b2cebd1f1cec92476ec0bfb3e7c5ade8"),
    "models/fr_out.ttpack.gz": (7452482, "4a24d437ff2209d0a3f573276ff98b6f3ea7a4313f207df56cdc48c9832533b6"),
    "models/gl.ttpack.gz": (3377528, "710f0caa9f5c2f6411806500f5cf38d23f6b84f8d6848e31ecfcdfac2c78aca6"),
    "models/gl_in.ttpack.gz": (7003343, "5dc3485e237370b51ea71dbeb5ac9533051428dff4b61ed635dd7e26c5598ec9"),
    "models/gl_out.ttpack.gz": (7451432, "2401c2908eca54575f60582ae89c1b4230d961b79a594d0af7f4b83e47629cf0"),
    "models/gu.ttpack.gz": (3392050, "7954e673819410d1c440ef72ec0b398b5cb2056c65b8beb13a5f7af7811c3e98"),
    "models/gu_in.ttpack.gz": (6988932, "da725b8fb94f6defdafa6e13e7f7db656ea1e29e3d5f4607c0ec7428948c50b3"),
    "models/gu_out.ttpack.gz": (7436269, "3e8cdcd8c6638c82dc67aa486b7ed016c39e48f1b691a15c213436cc7a326648"),
    "models/he.ttpack.gz": (3377565, "d9f054b5deaf16aa1f39e1c713f94ca84794f1421de36e8cc99bf9012ef95497"),
    "models/he_in.ttpack.gz": (7016354, "dd509728cfadfd89ed341aa63e60b145374b7b95bbb19817c4ee226013be93f5"),
    "models/he_out.ttpack.gz": (7461136, "d1b9c96bb356974c2f4d1cca8a0e83a0eb57f5d96884bcc487abb5953fb89235"),
    "models/hi.ttpack.gz": (3403029, "361eda6c85e461f1bfb92988467b4af79526c21c15b31f29b456bb4264abce38"),
    "models/hi_in.ttpack.gz": (7006245, "82d1c8ff3802810100791722f37ef6d68ddb6c43486bc7a9a8928ecb3aa76ffa"),
    "models/hi_out.ttpack.gz": (7438581, "1d8919d12169eb0c711d9654441656276508a2814d582eda6029e57979e30a94"),
    "models/hr.ttpack.gz": (3382127, "c90c193ac21f422d76549a1bd2a8c4a538634e2f06b44df1c44c0c6edf7a175a"),
    "models/hr_in.ttpack.gz": (7006960, "25ea64299fcfe7e976dfc3eba371ee18021cb3a6f189664069c5fac6fc4da07c"),
    "models/hr_out.ttpack.gz": (7440552, "55b3f708f413d75574e4911b46d1c8532ebce531fda6038062a82537ef61234b"),
    "models/hu.ttpack.gz": (3393430, "67f9396399992d794bb2bdc08bf49fd715a9c62c780536067b3c6a145fa95112"),
    "models/hu_in.ttpack.gz": (7015104, "f6a22586b6f74a925be8de517162f7f64506940dab5a602761e65bb96994ad3b"),
    "models/hu_out.ttpack.gz": (7460499, "70c56e247cdf01fa69f7f300b015953a92baf6a17d8a382b651ba48764fc7447"),
    "models/hy.ttpack.gz": (3405815, "b54b58dfc1e55602e7f830d53c94113f31e459f5a900a44b95239de515f64a06"),
    "models/hy_in.ttpack.gz": (6992563, "e7c75a35d5c60f5a46d2b5ee40d505d941ef97078fb41076be539817f8c8a7c7"),
    "models/hy_out.ttpack.gz": (7440826, "9e8f6a5f19fafb73cfc236ff33c9407323354cc711706e6140f1ca9f9d998fd0"),
    "models/id.ttpack.gz": (3374128, "2d71a8b006829ccfc8bd283b66ad8e9d395fd5c85f890c7533a7b8eed4babcff"),
    "models/id_in.ttpack.gz": (7006154, "f5f5d558425ef2c9cfc54eaf6f88aa68c9ecda9facc79f0fe5d1bc58cc96c8f4"),
    "models/id_out.ttpack.gz": (7401209, "767e4406f87f222869a85aaf5c390f61fb8e52ec4202cf1ea89450d0e7c26e39"),
    "models/is.ttpack.gz": (3386910, "18da7ec66d0225f896c73ec37f58a57190805a666ba5f0375f9bfffe1e613c38"),
    "models/is_in.ttpack.gz": (7007167, "938e134d6ed812f865dace487fae4b8cb634f1c656312c489ec09bfe68c994bb"),
    "models/is_out.ttpack.gz": (7455732, "6006255adae1c6002e6033018eedad32c4a9687cc5000d4aebf581d1ea7baf8f"),
    "models/it.ttpack.gz": (3382260, "728eeae1267a79d2ac5392bbd7e77035fd24f529a19302437304709011473caf"),
    "models/it_in.ttpack.gz": (7019381, "7159010f4f5ecaf968c3b5a3fe676ac08aac3d2fa24764cbc1ceaea129625e0d"),
    "models/it_out.ttpack.gz": (7459229, "2bc89a66c6c9c599b956e4d98c8f71e56a98c2a238d27751a97656819fb169c9"),
    "models/ja.ttpack.gz": (3390188, "1ff367141e9bea9ec113537f80625050cc4c384ec892ed69eb4ab0acad2b2f35"),
    "models/ja_in.ttpack.gz": (7017503, "bf8ad22c849a9dba140421783f6432d2a3ba9414dac5ab67e39d74d58d2e8509"),
    "models/ja_out.ttpack.gz": (7403329, "9ec620aeeb811007208c7bad026794727577853804ef3bb2d53e086eabed7391"),
    "models/jv.ttpack.gz": (3369059, "eecc1656dbaced7eb580083beb1207ca941224e8579833f9c702feaa16d7fc35"),
    "models/jv_in.ttpack.gz": (6999443, "63e596f40c403e27ed871789d9984d80efecef8c7ba40756ccaba0f4e8f9dcf7"),
    "models/jv_out.ttpack.gz": (7398668, "8d09fb28c8bdabb976b060a4be5a0ef83a48cc21aba9cd45c9d58836d2e65877"),
    "models/ka.ttpack.gz": (3402812, "1959d48eb6a84c37f7966c692a84d533f071c84123e8515475f163be83b08199"),
    "models/ka_in.ttpack.gz": (6993384, "6bb607a8f5d789587015068a94fbd0cf6fcd41d222f04ebed23e8cbddc6719d7"),
    "models/ka_out.ttpack.gz": (7437504, "fc65ed3016a7f6cfbac459b47f9cc3e8f4b82fd2dc50485446d6d2a3a264aa4e"),
    "models/kk.ttpack.gz": (3404135, "2c8a77debb7805aa25e3acc3d6f0f7c79eefebf4f75d06fa05f1fa65c04b937f"),
    "models/kk_in.ttpack.gz": (7006090, "5231b97efb1a2a9ee7160cd18b3d2547b507648f49df77ae74c1669a6360a1e4"),
    "models/kk_out.ttpack.gz": (7400285, "517cefe54125f9fe8f445956b9ab8598f313b64ec30ce769bb5d8440649de4e0"),
    "models/km.ttpack.gz": (3419899, "6b6fead6c2a50d4382cf690dc6b9d554235d2989cf7e5c59961c8a64edacec58"),
    "models/km_in.ttpack.gz": (7005980, "a6f7e060c5837e4647ba43ac07df16045efdfe8b61cf487c832a81b965f398b0"),
    "models/km_out.ttpack.gz": (7436735, "fdb4c60ee7aea062605a95699b9f18da88611c3d9adba4f88b994b22a20f60ff"),
    "models/kn.ttpack.gz": (3396591, "3c6b25c660112ec576f6a416615cf0e50148f55df70d4dfc55852eb35c089482"),
    "models/kn_in.ttpack.gz": (6993443, "23e9f6ca214d6912926695363580dfdc84d1926255121b657af542d1f8499cee"),
    "models/kn_out.ttpack.gz": (7398539, "9dc579c3bd7ac91fa31aad6f39950b21aa5221035f31e68a3dddf75cb2d86504"),
    "models/ko.ttpack.gz": (3385690, "b98e4ece7a44846edf5d50cae860072dded40af95c4bddc248e41d298cb68755"),
    "models/ko_in.ttpack.gz": (6992363, "7ebd1284df8b400b398f9a43e16c989350bac0892f358e0d941761e69d4e3c83"),
    "models/ko_out.ttpack.gz": (7397950, "a467ee11b9a10a9fb939b10bac33e8a9ab407d5aec4fc7382b53f039cad0031f"),
    "models/ku.ttpack.gz": (3394550, "04541d3caf0c99097fb85046f16fc621d1976f87ad975f2fe85398633cf56d41"),
    "models/ku_in.ttpack.gz": (6996873, "21aa0d16a11196ea65a7d561d3154b2f0a2b08f798a114e947a07ecca18e8ea3"),
    "models/ku_out.ttpack.gz": (7399638, "1665624e6a3e2a142a38e06d3dcf821f7effb660abb4585cfb9e31dfce9a2518"),
    "models/ky.ttpack.gz": (3408270, "f3c99b353d9e3fe4ce14201fc0488f0e3ec96a4dc6e6fcd9aff9d9154c834524"),
    "models/ky_in.ttpack.gz": (7010168, "e679fc443fd058161532c1fb960f38b93ba23a5ae8fb205f85cf4cc67081bb67"),
    "models/ky_out.ttpack.gz": (7398709, "62b13a9e22eb133392a8d3141a68ca1ad83291a7bb0dd0a81bca637206657b7a"),
    "models/lo.ttpack.gz": (3415249, "5ce58c010a99e1c4111cefa0638c3608a1cd6ebfd6b4a63bd57ea34caf4b2f90"),
    "models/lo_in.ttpack.gz": (6996360, "1ac8e4458e39eb04dc34b09dd0fc663fbb6864364dfe268f1deceb865aa6aac3"),
    "models/lo_out.ttpack.gz": (7429619, "6a5597a67dd83df687777b51e40794b93039dd17ca30d1da3157d3735f6bb8e2"),
    "models/lt.ttpack.gz": (3385021, "d78380a63bc7a7021f13070595cd0ab19f4ef15c959d9314ec9ab16a543f56f3"),
    "models/lt_in.ttpack.gz": (7009186, "ba958f01daaf74cb51309caf6f3b17be85a442cf6b52312d687de26f5243b7c6"),
    "models/lt_out.ttpack.gz": (7440323, "8f14825e3d4b78495b49a4a6d734fdc31ad8a055093a33dff9a1a0cafeda8997"),
    "models/lv.ttpack.gz": (3386453, "f3c1d73c82b9cc93c0965d98eae778f557ef6b32189745746baf238c6061d4bd"),
    "models/lv_in.ttpack.gz": (6991830, "a67746fdaa3980eedbbab3db898edfe23400c447488a0a4986bc080a0e9d151c"),
    "models/lv_out.ttpack.gz": (7439114, "5738768ae7e6cf269120f5f698175ef962409b60f6fe8100a6726ee247e7937a"),
    "models/mk.ttpack.gz": (3401900, "f1853d02f6e558682a6dd760b0ea05f192a6d5ae6f681bef5d2de371eb1aa9ed"),
    "models/mk_in.ttpack.gz": (7001455, "f65be2dcb8070a933a580dde4da7f6b62c21a319d1649e68eafff9fe0e0b2878"),
    "models/mk_out.ttpack.gz": (7437898, "3be386051d88860fbf09e2c10a122ff3add5d765b34ddc49ae50858f1274d41b"),
    "models/ml.ttpack.gz": (3395453, "a6486caec9f3c8db177854dccd94d99d00a8ae27686fdfa9f06d91e811c5baed"),
    "models/ml_in.ttpack.gz": (6999399, "cea9c4be6eadaaa34c8060a5bd20ac07532d85737ea7fb3c6ced9408fce8da6b"),
    "models/ml_out.ttpack.gz": (7398829, "3fca5785e701359a1b91998da1af53b450869c4cb65e88faa8ae03d7575e2b24"),
    "models/mn.ttpack.gz": (3391663, "35208542bb625d1afd37b044dfacbba2ef350760cd0c7f34dd1720b3e820e534"),
    "models/mn_in.ttpack.gz": (6980201, "ba70f083bb788e69720608815f56e0e907b9921e2c23b84f22beb63f3685789a"),
    "models/mn_out.ttpack.gz": (7438093, "0b624f6b07a4e13c819c32bbffc87dff63625e477cc0c3aef884dd721c8e81b0"),
    "models/mr.ttpack.gz": (3401585, "6bc009d32213874055cba2c3f89dcc1d142a67c187bc23382b9b1ff8cc9fcbc5"),
    "models/mr_in.ttpack.gz": (6991631, "f8baca72e96e7124f22ed50bd9b6a6b79c9acd32e1450e6a19ecf4fdb5f1bf8a"),
    "models/mr_out.ttpack.gz": (7438991, "077106087fdc0e138087df497f0447ebf78d789a324d421525a10edcf59c3c58"),
    "models/ms.ttpack.gz": (3374283, "9541d55f7658d96472cea286c2d48a89bc5796bc1190d5980b1882096ce13d12"),
    "models/ms_in.ttpack.gz": (7012281, "e418b3f2e3ee0f664a166ad17d50186fef133b5955245a4dcc08ecbc18085338"),
    "models/ms_out.ttpack.gz": (7399537, "42922f3caa060e83ff968969f9d44b829daa52ac9948e4630db62a8acb81486d"),
    "models/mt.ttpack.gz": (3383308, "1feeaa43ad2ed620d85095d69194e93adfd3952b892ee58efd3aacf4e277e547"),
    "models/mt_in.ttpack.gz": (7009613, "e0078a17a64397c85657bf087089e3472adb3ed0d46dd3b7ae2af69b6e055358"),
    "models/mt_out.ttpack.gz": (7460085, "e0248531e5a7510d958778752a82506bce4b34df6fd617bc736e88311f5b8d19"),
    "models/my.ttpack.gz": (3334082, "6ee24e0dbe1b5a52d501b4bd3a853191c553a3d6df928cc2c2bf19576930bc5c"),
    "models/my_in.ttpack.gz": (7013414, "21ef5c2ae0cdf37dea59c3486e75160d4fe24447f144f567c736240d271f99d0"),
    "models/my_out.ttpack.gz": (7442684, "b02f57d88cb458c33441866e75f1d0e26b31c68d3318c246ae8368b47f2ece08"),
    "models/ne.ttpack.gz": (3403907, "abff2c19d9eefb166f5162d0845adb97cd84a492723d9bad5e737495a766ad49"),
    "models/ne_in.ttpack.gz": (6997796, "338f953470136c1ed87c6dbc782e3155023cb17e62ab7e1bd1d238a6d112b8f8"),
    "models/ne_out.ttpack.gz": (7435864, "112ae000c765532b054b67416c5520506d375b35cce167a1781e27f90e813d18"),
    "models/nl.ttpack.gz": (3381864, "11e4bd63b1479ddb392a3aad91561725d3bfda65dbd3124fe07233c5c98364ac"),
    "models/nl_in.ttpack.gz": (7014683, "ec22abd25caf308425b7732896624cb06d701266eec8790d632933f076f610a3"),
    "models/nl_out.ttpack.gz": (7460399, "fb28fabb8d056606c46918f1089389bf7a05a22abc2b2f5c72d2a96a271c22c0"),
    "models/no.ttpack.gz": (3380034, "c7aed085c24e3a5ae9c60f9e73e53fbf3460a23ff12be46cd4ad0d96a7ae5fe8"),
    "models/no_in.ttpack.gz": (7010545, "ce62448e58b793445ddfb01dd860e4e129cd952e6d58cb31df1697c4b81d2313"),
    "models/no_out.ttpack.gz": (7458621, "a8229c1c336d2391733a0b5223f62e297c2bcacefcfefa487325a3a8d08fe7fc"),
    "models/or.ttpack.gz": (3410192, "b1fe095dd5b87a3c235c0080e0028ce6a9c89747f8df8ccb7481c639a319b838"),
    "models/or_in.ttpack.gz": (6990995, "8ab580095fd633dac22b685224be91307a3d460874543bf48e893c465cd5e213"),
    "models/or_out.ttpack.gz": (7396038, "f6c5a1b6e7e0aa40e7646ee23b17a3ed9c8ef5a0a45f069dfe57336ff6c96015"),
    "models/pa.ttpack.gz": (3388779, "42c643c5b644c12dc0ba22bd50f1e091d17e01de342e598384adf79d2f89f80a"),
    "models/pa_in.ttpack.gz": (6986550, "1e405e884e2fd78812b723c97bb49ab87807940954a396565206892792045ed2"),
    "models/pa_out.ttpack.gz": (7437529, "c4fcbb3f58495e1a42f0147db3cb2aa96ae83f04c9d077b39aa8eb7103d3664b"),
    "models/pl.ttpack.gz": (3386460, "3ccffe189d7455fd5668598f04297dfdc4cb97b8245a14164cac5bec14d2f870"),
    "models/pl_in.ttpack.gz": (7015779, "e82fc8ad2cbb94d491008fc929cc700ec44c20b5f3ea44628f7fd93d974a47af"),
    "models/pl_out.ttpack.gz": (7443220, "8144e3d18d42bb65d56d0dcd8fe443fe4415093386363f059f84b1990687e83f"),
    "models/ps.ttpack.gz": (3389734, "2e36d95f610cfc1757089955c17302d8e32c35dadb76e51c6f138a756cf1c356"),
    "models/ps_in.ttpack.gz": (7001597, "ac932c0351449ad8ec78360dc376598e23d51bacd48e0b582003a40c4a18708b"),
    "models/ps_out.ttpack.gz": (7436460, "ae0ef374910865ba1ea2735825e9927def026e647fb0b7e10c5200df134fb398"),
    "models/pt.ttpack.gz": (3380506, "ad5524f92d88f98a86a1dc075e95ee1436fee374484844f53730fc1e04922235"),
    "models/pt_in.ttpack.gz": (7018898, "549e5cbaee710663cd58c119be3418f218cd1cc7683a198038b124779f4a92df"),
    "models/pt_out.ttpack.gz": (7459707, "23c5c3123f10efb1a025658994cd70b1b6b8388918509a49971cc972a7048ce7"),
    "models/ro.ttpack.gz": (3383101, "d5b9337b6c9b0ef012f92248419a062b478b798956a00472713a03f7bc79deae"),
    "models/ro_in.ttpack.gz": (7017321, "268664dcace209706d0b16633ce16afddaa0c6be4984e8d8306d4e068edf9fd4"),
    "models/ro_out.ttpack.gz": (7449489, "3ae647a69a14006904c4e3370c24d230b5ccb9a3995446ecb23374a0b70ff4c9"),
    "models/ru.ttpack.gz": (3397292, "b4041eddecad60c93b49ed906a7a3864a6c6d42451f3082aa15a4e2a1e8d3ed9"),
    "models/ru_in.ttpack.gz": (7020295, "7de9485f525ab82d7eb09cd00492aa8705fa763337df9c064e31ffeb4a0ea332"),
    "models/ru_out.ttpack.gz": (7472329, "6b6160a7bb3071c0281c5c064c513cce7ca57cc4c08758d91f77141819f72c7b"),
    "models/si.ttpack.gz": (3400159, "54b5cb919ea8da564a5f5580b95ce9ca832065c410b64f18618ef19e238e09f4"),
    "models/si_in.ttpack.gz": (6970604, "add8420f67f243ae1026dafeb188e165efc0a237e9ec1c8c7f31522c151bc859"),
    "models/si_out.ttpack.gz": (7396488, "2733a269b7e7661c86a6ba7b143fbe578f568c5b986193e3e97d6c2a7b02e856"),
    "models/sk.ttpack.gz": (3385979, "975473fc544e421830eb13fe68bad88db7a61f7dd6763515062ecd766e9888e5"),
    "models/sk_in.ttpack.gz": (7013771, "6f71261f048623c7c859f2f47a854b14f5e2a25e8bbbfb0bcfda5f4cef1bbc6e"),
    "models/sk_out.ttpack.gz": (7441522, "967261b41a6d37ba9d6532d3795e50ea57f76ddf6a60dd74cda1c6c9af6a3830"),
    "models/sl.ttpack.gz": (3380524, "696b6770e3502f198fd046bd71e86444bc8da1634dd6678521b129aac32c02be"),
    "models/sl_in.ttpack.gz": (7000951, "cd67d7ab356c113384fe8634cd6208f856d05b449c84b60869ad837e4a8a28a3"),
    "models/sl_out.ttpack.gz": (7438624, "ddee604cdd3c89d3e7b627353ccfbb99d68f87050d0c54b396dcbd9315c59763"),
    "models/so.ttpack.gz": (3379146, "145b0535b46587c0f192504c904fe436cb46a0039090ecb1859cac0d5f7ee8c8"),
    "models/so_in.ttpack.gz": (6988760, "d68ae80e7d01545217fbd60e46e307ba2b87eb485212ab0a682ea849afb377e3"),
    "models/so_out.ttpack.gz": (7456041, "a99b4b3f3a832dc28ad812cdff50d954b5ab408edb78886a5728d509fabcdb1d"),
    "models/sq.ttpack.gz": (3382852, "b14b1b50d7defb2dcb19e3ce7c69639ce68f80dc38f8ec0d21ef8757ae7c4bc4"),
    "models/sq_in.ttpack.gz": (7005426, "6e4cb987c945f367ba01fce663a78e6826e0583ee1265f56ae669ba52361e482"),
    "models/sq_out.ttpack.gz": (7435064, "8c0af084c93b4321d6ad448755cde2a59d75ae45b6df9597c14217a57b0f868c"),
    "models/sr.ttpack.gz": (3392950, "84699322230851d4f709873b5ae1dfb752b8513f80d4ef84b745ca871fae7ad5"),
    "models/sr_in.ttpack.gz": (7018944, "095d75bdea45981005ca43f9ba65ebb035723e1538e9b657592a0b75d3de8c27"),
    "models/sr_out.ttpack.gz": (7453140, "30060c0add0e8992e84cf1fff579f526f7a15f8d526a7abf6b6480b6f1b1560e"),
    "models/sv.ttpack.gz": (3386586, "f00663b3bad07d0a1a0d5d924e54bf4832550be9e3ae70cc251164c77b6f1d4f"),
    "models/sv_in.ttpack.gz": (7013392, "a8848e3bcbdff742e7f098f7235a771d96b357a377473f854a5de9796decdcda"),
    "models/sv_out.ttpack.gz": (7459740, "2239d8db93296a113f84f4c012ff03a5a5ae00576ac043a7e38d766212edadf8"),
    "models/ta.ttpack.gz": (3396960, "45d16374d3617e8913857df7e593417acf3c8f01ff0a954dcb56635f9edb2ac5"),
    "models/ta_in.ttpack.gz": (6996051, "51ecd2f0f3ca0f25df4170c712f9cda0729408f9f82143225e3561afaf2f008a"),
    "models/ta_out.ttpack.gz": (7401013, "88a4ea5b76cf618f5370eb2785b94e8ac98c49b5a6ae6a368660c55897dc2875"),
    "models/te.ttpack.gz": (3405337, "cdf6f83590fc070edc5b6c4c1bac1eb47ab72ade63359507e030f7a476b4ee91"),
    "models/te_in.ttpack.gz": (6998664, "71e5cbfe86f8a091995003d18d619c7ce659b3c1dc3bf0f8603c4a2cf4d8fec9"),
    "models/te_out.ttpack.gz": (7398404, "511d8605add65de8f0f94a440e9e3a22b9bf79190c50bbfb3b66240231b83840"),
    "models/tg.ttpack.gz": (3395179, "e975c2de5be92a68bf7b982d20bacb4f16327b13128d14482c82f58ad3eba87c"),
    "models/tg_in.ttpack.gz": (7012117, "115c2c10e08b324c6dcb879d8e09450f9736a29f04c251619fb3d5abe8dc5ff4"),
    "models/tg_out.ttpack.gz": (7401382, "2863ac1000cd311dc25d6afb565cd1fc74c1ff527e9ceea0831f8da532f4b712"),
    "models/th.ttpack.gz": (3412928, "c8ee260389223a8b3fb00c782cd6941d6c4f042a93b1994efed2224d644bdd05"),
    "models/th_in.ttpack.gz": (7017665, "689ee8fae191b3a12a7ca2aff159bb078c9c9ec8be47b9310ad207fad0023d39"),
    "models/th_out.ttpack.gz": (7439551, "cc46bf62b2f6fbcc19520fbd4701982944ec574d13e2a80ef717b4724e8bd1ba"),
    "models/tk.ttpack.gz": (3380901, "9183b864a2dcaa7cd4d672a758826953933869f522e66608d0a5d589ec76761b"),
    "models/tk_in.ttpack.gz": (6994813, "3aa07987c0288f5242a1fe4fbe0a0b6a4df3f20fcde8c31e1aadda73509cff92"),
    "models/tk_out.ttpack.gz": (7392316, "86d88ffb53c46810d51d7770dd8ba6c0ef6610e6d34c071f8b11cfef7b96acaa"),
    "models/tl.ttpack.gz": (3377164, "c82b97a07a7ff0815a1b6aed4c5dc2a976bf9cbb04e76ddadf8a6a360bc542cf"),
    "models/tl_in.ttpack.gz": (7002192, "a708fd33de09245224d961dea2543d61a58b7a95a41de66a10e04c9b48481a45"),
    "models/tl_out.ttpack.gz": (7400382, "aca4266e2edc82faf39f1ea437d48300cf5cec491ee6026be4b9babb71315241"),
    "models/tr.ttpack.gz": (3386264, "4b0abd500cf4d40918f9856764c3c5f1d1c1d73fd3cd7a436e6fa21cd154c921"),
    "models/tr_in.ttpack.gz": (6998549, "2e46bfab4de68295d6449f9ae988a14d1a82fe09e91d1c04f85ac360cbd26a56"),
    "models/tr_out.ttpack.gz": (7404933, "333122ab30094812934da6501912ba4cccc2f63b3f7e4eedec7bb1233fc5a5da"),
    "models/tt.ttpack.gz": (3396973, "51d12e4f7d4e805f28791695f79040e5c874144cf8e847c7a25f951f2b842af6"),
    "models/tt_in.ttpack.gz": (7001421, "521c81c2bf24e29ac91dfc939f2cbcb610e0442bf138b593c91c1c80d7f82338"),
    "models/tt_out.ttpack.gz": (7395558, "cc465953c950b31fe942c33949c6676c40f4317a6224f91558e1f32bc479713f"),
    "models/uk.ttpack.gz": (3388325, "3474364633db79a59ebbc6f93a3fea3b02f2498c0d00ddac35c65672daf222c4"),
    "models/uk_in.ttpack.gz": (7006911, "9f46461fc7eaa5e3396e16a36b8f52101152a58613296cb2e10dc7ba90cb21b9"),
    "models/uk_out.ttpack.gz": (7438969, "a3f9720b3ba6e0b397ffe2c866b53e078d2621686c4eea04cbc1d3cc634191c5"),
    "models/ur.ttpack.gz": (3383618, "1ba75d0da261dbe9d50325a256336e5e19606a3c20686ba518e4f6e5e5ef96cf"),
    "models/ur_in.ttpack.gz": (7011668, "595be19e7c0bcfddce2a1f3a8e16a3daf2d2548b6a02bea562df54acf92e553a"),
    "models/ur_out.ttpack.gz": (7440682, "586fe42357037f836b73323285357d3e73972d131a2a694af87e3efb4d9e8971"),
    "models/uz.ttpack.gz": (3391899, "cffafc8ce5ac5b3b4205855ec0807767ef8a6cf7ca0b0e395dcc2c5515ad8bb9"),
    "models/uz_in.ttpack.gz": (7009632, "8152a2a9d2bf4702b8ab418aaa8d8d712d8490d9375284730f454844e2abc146"),
    "models/uz_out.ttpack.gz": (7408571, "d66cfbc30111b3f26f0ffd427176e8368ae87af0955e73d4e843c1d4bbd75e54"),
    "models/vi.ttpack.gz": (3367444, "19dc32c9ece14d0aecef3c802caea3bc2c53d232679e41ba8ab4f9b541a68bc8"),
    "models/vi_in.ttpack.gz": (6990790, "e5013edce0b8f6eb302b15b13af3d23d974230558c6e3cccf3a46d2d1c6a56cb"),
    "models/vi_out.ttpack.gz": (7433852, "19a2326ec7ab6ae7d083e4123c60536d4d18effd47d9548582e2b4743e98e5b5"),
    "models/yue.ttpack.gz": (3371774, "2e59899ce6e9310e9eba25c351fc398bf9926ca1e3a7f9e3c52a465fce3ecc45"),
    "models/yue_in.ttpack.gz": (6975699, "80a08dd6ddce6ea419762dd77800250bf65ce30609ff9692b70cda3ce9a49bdb"),
    "models/yue_out.ttpack.gz": (7418168, "86bc1d5ec8a3142daf6e66cc67f3bde6cacc5f7031ef6c927173528a60279074"),
    "models/zh.ttpack.gz": (3374439, "d47ae42daf47c09174c355e9b4447f2cc4c7ceed9b3c1acb7d46531b194abaac"),
    "models/zh_in.ttpack.gz": (7000540, "a6ed93462a371f4043e5817effe8c952d51cc897709bb680a10576b81e498c73"),
    "models/zh_out.ttpack.gz": (7429201, "0497c622784db5e61e1d86cf091b9b0b773e5f3c3441b76365717ce78dc34faa"),
}

LANGUAGES = sorted(Path(k).name.split("_")[0] for k in _ASSETS if k.endswith("_in.ttpack.gz"))

# Adapted from TinyTranslate (https://github.com/dkaraush/tinytranslate) — WebAssembly loading and stream ABI.
_HOST = r"""
const [src,dst,manifest] = Deno.args;
const expected=JSON.parse(manifest);
async function file(name) {
  const data=await Deno.readFile(name);
  const [size,hash]=expected[name];
  const digest=new Uint8Array(await crypto.subtle.digest("SHA-256",data));
  if (data.length!==size || Array.from(digest,b=>b.toString(16).padStart(2,"0")).join("")!==hash)
    throw Error("File changed");
  return data;
}
const x=(await WebAssembly.instantiate(await file("web/tinytranslate.wasm"),{})).instance.exports;
function put(b) {
  const p=x.tinytranslate_alloc(b.length);
  if (!p) throw Error();
  new Uint8Array(x.memory.buffer).set(b,p);
  return [p,b.length];
}
async function pack(name) {
  const raw=await file("models/"+name+".ttpack.gz");
  const input=new Response(raw).body.pipeThrough(new DecompressionStream("gzip"));
  return put(new Uint8Array(await new Response(input).arrayBuffer()));
}
const err=x.tinytranslate_alloc(256);
const core=await pack("core");
const c=x.tinytranslate_core_load(...core,err,256);
x.tinytranslate_dealloc(...core);
if (!c) throw Error();
const args=[];
for (const key of [src,src+"_in",dst,dst+"_out"]) args.push(await pack(key));
const t=x.tinytranslate_load(c,...args.flat(),err,256);
if (!t) throw Error();
for (const b of args) x.tinytranslate_dealloc(...b);
const dec=new TextDecoder("utf-8",{fatal:true});
function translate(text) {
  const a=put(new TextEncoder().encode(text));
  const s=x.tinytranslate_stream_new(t,...a,1,4,0);
  if(!s) throw Error();
  let result="",steps=0;
  for (;;) {
    const p=x.tinytranslate_stream_next(s);
    if (!p) break;
    const m=new Uint8Array(x.memory.buffer);
    const end=m.indexOf(0,p);
    if(end<0 || ++steps>2048) throw Error();
    result=dec.decode(m.subarray(p,end));
  }
  x.tinytranslate_stream_free(s);
  x.tinytranslate_dealloc(...a);
  return result;
}
let buf="";
for await (const chunk of Deno.stdin.readable.pipeThrough(new TextDecoderStream())) {
  buf+=chunk;
  while(buf.includes("\n")) {
    const end=buf.indexOf("\n");
    console.log(JSON.stringify(translate(JSON.parse(buf.slice(0,end)))));
    buf=buf.slice(end+1);
  }
}
"""


def folder() -> Path:
    return cache_root(user_cache_dir()) / "tinytranslate" / PIN


def language(tag: str) -> str:
    return {"zh-Hans": "zh", "zh-CN": "zh", "fil": "tl", "nb": "no", "iw": "he"}.get(tag, tag)


def files(source: str, target: str) -> dict[str, tuple[int, str]]:
    target = language(target)
    if source == target or source not in LANGUAGES or target not in LANGUAGES:
        raise ValueError("Unsupported language pair")
    keys = ["web/tinytranslate.wasm", "models/core.ttpack.gz",
            *(f"models/{name}.ttpack.gz" for name in (source, source + "_in", target, target + "_out"))]
    return {k: _ASSETS[k] for k in keys}


class Unavailable(RuntimeError):
    pass


def missing(root: Path, source: str, target: str) -> list[str]:
    if distribution.is_store_build() or not find_deno():
        raise Unavailable
    return [k for k, pin in files(source, target).items() if not downloads.is_verified(root / k, *pin)]


Progress = Callable[[int, int], None]


def install(root: Path, source: str, target: str, approved: list[str],
            cancel: threading.Event, progress: Progress) -> None:
    needed = missing(root, source, target)
    if not set(needed) <= set(approved):
        raise downloads.DownloadError("Check files again")
    size = sum(_ASSETS[k][0] for k in needed)
    done = 0
    for k in needed:
        downloads.raise_if_cancelled(cancel, "TinyTranslate")
        offline.require_online("TinyTranslate")
        n, digest = _ASSETS[k]
        downloads.download_verified(
            f"https://raw.githubusercontent.com/dkaraush/tinytranslate/{PIN}/{k}",
            root / k, size=n, sha256=digest, what="TinyTranslate", cancel_event=cancel,
            progress_cb=lambda count, total: progress(done + count, size))
        done += n


# Keep boundaries outside the model. Even emoji placeholders can disappear.
_LABEL = re.compile(r"^[ \t]*(?:[-–—][ \t]*)?([\w.'’ \u200c-]{1,48})[:：](?!//|\d)[ \t]*", re.M)
_SPEAKER = re.compile(r"(?:speaker|گوینده)[ _]\d+", re.I)
_PROTECTED = re.compile(
    r"("
    r"</?[^<>\n]+>|\{\\[^{}\n]*\}|&(?:#\d+|#x[\da-f]+|[a-z]+);|"
    r"(?:https?://|www\.)[^\s<>]+|(?<![\w.+-])[\w.+-]+@[\w.-]+\.\w+|"
    r"[+−-]?\d+(?:[.,:/،٫٬-]\d+)*[%٪]?)", re.I)
_NUMBER = re.compile(r"[+−-]?\d+(?:[.,:/،٫٬-]\d+)*[%٪]?")
_LOOP = re.compile(r"(.{1,40}?)\1{3,}", re.I)


def matches_script(result: str, target: str) -> bool:
    expected = {"fa": "ARABIC", "ar": "ARABIC", "zh": "CJK", "th": "THAI",
                "en": "LATIN", "de": "LATIN"}.get(target)
    return not expected or any(unicodedata.name(c, "").startswith(expected) for c in result if c.isalpha())


def valid_output(body: str, result: str, target: str, *, numbers_allowed: bool = False) -> bool:
    if target and len(body.split()) > 1 and body.casefold() == result.casefold():
        return False
    return bool(matches_script(result, target) and any(c.isalpha() for c in result)
                and not re.search(r"[\r\n\x00<>]|https?://|www\.", result, re.I)
                and (numbers_allowed or not re.search(r"\d", result))
                and len(body) <= len(result) * 8 and len(result) <= max(64, len(body) * 6)
                and not _LOOP.search(result + " ")
                and (not result.endswith(("…", "...")) or body.endswith(("…", "..."))))


def translate_line(text: str, infer: Callable[[str], str], target: str = "",
                   speakers: frozenset[str] = frozenset()) -> str:
    if len(text) > 4096:
        return ""
    parts: list[str] = []
    for row in text.split("\n"):
        if parts:
            parts.append("\n")
        if match := _LABEL.match(row):
            name = match[1].strip()
            short_name = (len(name) <= 16 and len(name.split()) <= 2
                          and all(part.rstrip(".").isalpha() for part in name.split())
                          and (name.istitle() or name.isupper()))
            if name in speakers or _SPEAKER.fullmatch(name) or short_name:
                parts.extend(("", match[0]))
                row = row[match.end():]
        parts.extend(_PROTECTED.split(row))
    # Keep number context when the decoder accounts for every digit. Restore
    # the original script even when the translation moves the number.
    numbers = parts[1::2]
    if (numbers and all(_NUMBER.fullmatch(n) for n in numbers)
            and any(c.isalpha() for c in text) and len(text.encode("utf8")) <= 480):
        candidate = infer(text).strip()

        def decimal(value: str) -> str:
            return "".join(str(unicodedata.decimal(c, c)) for c in value)

        if ([decimal(n) for n in _NUMBER.findall(candidate)] == [decimal(n) for n in numbers]
                and valid_output(text, candidate, target, numbers_allowed=True)):
            original = iter(numbers)
            return _NUMBER.sub(lambda _: next(original), candidate)
    for i in range(0, len(parts), 2):
        part = parts[i]
        body = part.strip()
        if not any(c.isalpha() for c in body):
            continue
        # Avoid silently truncating a pathological cue, including unbroken CJK.
        if len(body.encode("utf8")) > 480:
            return ""
        result = infer(body).strip()
        if not valid_output(body, result, target):
            return ""
        parts[i] = part.replace(body, result, 1)
    return "".join(parts)


def fill(draft: Draft, source: str, infer: Callable[[str], str],
         cancel: threading.Event, progress: Progress) -> None:
    files(source, draft.target)
    if any(line.machine and line.machine != source for line in draft.lines):
        raise ValueError("Different source language")
    total = draft.empty
    labels = Counter(m[1].strip() for line in draft.lines
                     for m in _LABEL.finditer(line.payload or line.original))
    speakers = frozenset(name for name, count in labels.items()
                         if count > 1 and any(c.isalpha() for c in name)
                         and (len(name.split()) <= 2 or name.istitle() or name.isupper()))
    done = 0
    for i, line in enumerate(draft.lines):
        if cancel.is_set():
            break
        if line.translation:
            continue
        text = translate_line(line.payload or line.original, infer, language(draft.target), speakers)
        if cancel.is_set():
            break
        if i and text == draft.lines[i-1].translation and line.original != draft.lines[i-1].original:
            text = ""
        draft.suggest(i, source, text)
        done += 1
        progress(done, total)


def run(root: Path, draft: Draft, source: str, cancel: threading.Event, progress: Progress) -> None:
    assets = files(source, draft.target)
    deno = find_deno()
    if distribution.is_store_build() or not deno:
        raise Unavailable
    if cancel.is_set():
        return
    cmd = [deno, "run", "--no-config", "--no-lock", "--no-prompt", "--cached-only",
           "--no-npm", "--allow-read=.", "data:application/javascript;base64," +
           base64.b64encode(_HOST.encode()).decode(), source, language(draft.target), json.dumps(assets)]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    with subprocess.Popen(cmd, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=flags,
                          env={**os.environ, "DENO_NO_UPDATE_CHECK": "1"}) as child:
        finished = threading.Event()
        deadline = time.monotonic() + 120

        def watch() -> None:
            while not finished.wait(.15):
                if cancel.is_set() or time.monotonic() > deadline:
                    child.kill()
                    return

        def infer(body: str) -> str:
            nonlocal deadline
            assert child.stdin and child.stdout
            deadline = time.monotonic() + 120
            child.stdin.write((json.dumps(body) + "\n").encode())
            child.stdin.flush()
            reply = child.stdout.readline(65536)
            if not reply.endswith(b"\n"):
                raise RuntimeError("TinyTranslate stopped")
            return json.loads(reply)

        try:
            threading.Thread(target=watch, daemon=True).start()
            fill(draft, source, infer, cancel, progress)
        finally:
            finished.set()
            child.kill()
